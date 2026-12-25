# outload

Run Git worktree commands on another Mac over SSH. Worktrees and repositories on the same worker account share one CPU budget and queue. Inputs are frozen locally before upload, so you can keep editing, disconnect after acceptance, or collect outputs later.

![outload overview: a client Mac freezes Git worktree inputs and sends them over SSH; the worker Mac shares one CPU budget across worktrees and repositories, queues jobs that do not fit, runs each worktree in a cached lane, and returns logs and outputs](docs/assets/overview.svg)

## Quick start

Both Macs need Python 3.11+ and SSH access. Put `outload` on the client's `PATH`, install the worker, and save your default destination:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/outload" ~/.local/bin/outload
export PATH="$HOME/.local/bin:$PATH"
outload setup build-mac
outload register build-mac
outload exec --output report.md -- cp README.md report.md
outload stats --project
```

`setup` captures the worker account's login-shell `PATH` and defaults `--cpu-budget` to `100` units per logical CPU (for example, `outload setup build-mac --cpu-budget 800` reserves at most eight busy cores' worth of estimated CPU). Override the registered host per request with `--host HOST`, or pass `--host local` for local testing. Submitted jobs always stay bound to their original host.

## Usage

Prefix noninteractive commands with `outload exec --`. Keep single tests and quick lints local. Offload full test suites, clean builds, headless browser checks, and other jobs that compete across worktrees. Keep device-specific work (installation, manual UI checks, measurements on attached hardware) on the target Mac.

```sh
outload exec -- cargo test --workspace
outload exec --output reports --dest ./coverage-result -- make coverage
outload exec --report test-results -- npm run test:e2e
outload exec --dry-run -- make test
```

`exec` snapshots the Git worktree root, runs in the caller's relative directory, prints combined command logs to stdout (or to stderr with `--json`), and returns the task's exit code. Failed commands can publish diagnostic reports. For asynchronous execution, pass the same input and execution options to `submit`, then collect with `wait ID`, `logs ID`, and `receive ID [NEW_DIR] [--release] [--json]` (`--dest`, `--keep`, `--json`, and `--preflight` are not accepted by `submit`).

If a connection drops, follow the diagnostic instead of re-running blindly: rerun elsewhere only when reported as not submitted, use `outload resume ID` when acceptance is uncertain (resends the frozen input only if absent), and continue an accepted job by its ID with `wait`, `logs`, and `receive`.

### Inputs and `outload.toml`

Git selects tracked and non-ignored files across the worktree, including uncommitted edits, while automatically omitting `.git`, `.outload`, `.env*`, `.npmrc`, `target`, and `node_modules`. An optional root `outload.toml` defines static project defaults:

```toml
[project]
exclude = [".work"]
preserve = [".work/compiler-cache"]
```

`[project]` also accepts `name` and `include`. On the CLI, `--exclude`, `--include`, and `--preserve` take Git-root-relative paths (`--include` overrides ancestor exclusions, except `.git`, `.outload`, `.env*`, and `.npmrc` remain blocked). Pass non-secret environment variables with `--env NAME=VALUE` or `--pass-env NAME`. Preview the exact file list offline with `exec --dry-run`.

### Personal settings, profiles and scripts

Run `outload context` in any worktree to see the worker alias, applicable paths, available profiles, helpers and personal guide. The text view also shows a shared execution guide before any personal advice. In JSON, `guide` contains only the personal guide. This works offline, without a registered host or a project config. Use `outload context -P e2e --json` to inspect one resolved profile. The `directory` field points to a personal directory under `$OUTLOAD_HOME/projects/` (default `~/.outload/projects/`). Linked worktrees share it via their resolved Git common directory. Independent clones have separate directories.

To get started, create that directory and add any of these optional files there. No changes to the target repository are required.

- `config.toml` defines input defaults and named execution conditions.
- `guide.md` contains local advice for humans and agents. Only `context` displays it.
- `scripts/` holds regular helper files. Only helpers selected by the active profile are sent. Mark commands executable.

```toml
[project]
exclude = [".work"]

[profiles.e2e]
cpu = 400
require_login_session = true
reports = ["test-results"]
# helpers = ["with-preview"]    # provide scripts/with-preview first
# secrets = ["TEST_TOKEN"]      # variable names only
```

```sh
outload exec -P e2e -- npm run test:e2e
outload exec -P e2e --include .work/repro.mjs -- node .work/repro.mjs
```

Optional profile `cwd = "service/app"` requires running from that directory relative to the Git root (`"."` for the root). A mismatch stops submission, including dry runs, without changing directories. You can still inspect the profile with `context` from anywhere in the worktree.

Only explicit `-P NAME` selects a profile. Repository `outload.toml` cannot select personal helpers or secrets. The input lists (`include`, `exclude`, `preserve`) combine across the repository, personal project, profile and CLI, with the usual explicit include rules. CLI `--cpu` wins. CLI reports and secret names extend the profile. Report paths are relative to the command's working directory.

Selected helpers are frozen with the input, extracted outside the lane, exposed via `OUTLOAD_SCRIPTS` and prepended to `PATH` for that job. Use distinct names to avoid shadowing installed tools. Provide runtimes and dependencies on the worker or install them in the command. For one-off servers, bind a free loopback port and pass its URL to the test in the same job. The runner terminates remaining processes in the command's process group on exit. Commands that create separate sessions or process groups must clean those up themselves.

### Temporary secrets

Resolve credentials on the client. A worker can run unattended after acceptance. For example, supply values through a secret manager or a local file:

```sh
op run --env-file="$HOME/.config/test-refs.env" -- outload exec --pass-secret TEST_TOKEN -- make integration
outload exec --secret-env-file ~/.config/integration.keys --pass-secret TEST_TOKEN -- make integration
```

- Repeat `--pass-secret NAME` to select variables from the client environment. With `--secret-env-file FILE`, the file is the source. Without selected names the file supplies **all** its keys. Use LF or CRLF to separate literal UTF-8 `NAME=VALUE` lines, blank lines and full-line `#` comments. Use bare values. In `KEY="value"` the quotes are part of the value. There is no expansion, `export` syntax or environment fallback for missing keys. The file and encoded set must each fit in 128 KiB.
- Values travel separately over the same SSH connection. The selected file is excluded from source packing. Only names go in the frozen command and receipt. The client keeps values in memory for upload. The worker stores a private file (0600) during queueing and removes it before starting the command. Cancellation and startup failures also trigger cleanup. GC removes abandoned files after a crash.
- On an uncertain submission, `outload resume ID` first checks the original worker. Only a missing job needs the same names supplied again via the environment or `resume ID --secret-env-file FILE`. A retry cannot replace an accepted job's secrets.
- Use trusted code and a trusted worker account. Jobs running as the same OS user share access to that account. The command and its children can copy secrets into logs, traces, caches and generated files. Limit what you pass, remove generated authentication state, and inspect report contents before sharing. Keep values out of arguments, `--env`, `--pass-env` and configuration.

Update the worker with `outload setup` (including your usual policy options) before using reports, helpers or secrets. A client requiring an unsupported feature stops before sending the payload.

### Lanes and CPU budget

Each `(client hostname, worktree root, lane)` gets a serial cached workspace on the worker (`--lane` defaults to `default`). Before each command, `outload` refreshes source files, clears declared `--output` paths, and retains real `target` and `node_modules` directories, `preserve` paths, and `OUTLOAD_CACHE`. Commands must still succeed with an empty cache.

When `--cpu` is omitted, the worker estimates CPU from the median of up to five recent successful runs of the same command (`100` = one busy core; initial default `100`). An idle worker always starts its first eligible job; additional concurrent jobs must fit the remaining budget, pass the macOS memory-pressure check, and satisfy optional `--min-free-gib` and `--max-load` setup thresholds. A job waiting only for CPU blocks smaller jobs from bypassing it after 30 seconds.

### Outputs and macOS sessions

| Option | Command exits 0 | Command exits nonzero |
| --- | --- | --- |
| `--output PATH` | All declared paths are required | No products published |
| `--report PATH` | Collect existing paths | Collect existing paths and preserve the failure code |

Both flags are repeatable and caller-relative. Paths must be distinct and non-overlapping. Use fresh report paths outside the input snapshot (exclude previous reports if necessary). Missing reports are allowed. If a report cannot be archived safely, the worker logs a warning and skips that report without relaxing validation of required outputs. JSON lists their relative names in `missing_reports` after collection. If a command fails and produces none of its requested reports, `exec` also warns on stderr. If nothing is produced, no archive or destination is created. Cancellation and interruption do not publish partial results.

On macOS the combined `ditto` ZIP preserves internal relative symlinks, executable modes, and bundle metadata. By default, results are published to a temporary directory kept for 3 days. `--dest NEW_DIR` writes permanently under an existing parent. `exec` releases the worker archive after delivery unless `--keep` is set. Inspect `outputs` and `reports` in the JSON response for delivered absolute paths. Check `status ID` for `artifacts: "available"` before manually receiving results, including after a failed `wait`.

When available, the worker runs inside the account's macOS login session (including while the screen is locked). Pass `--require-login-session` when Keychain or GUI session context is mandatory, and run `outload probe [--notary-profile NAME]` to inspect login-session availability and visible signing credentials.

## Network-aware transfers

Use one SSH alias per worker account, configuring direct-link preference and LAN/VPN fallback in OpenSSH. Each `outload` SSH connection disables socket sharing so new transfers follow the active route, and checks route cost before every upload, log, and result stream.

```sh
outload probe --route
outload exec --preflight --json --output dist -- make build
outload exec --json --output dist -- make build
```

`--preflight` builds and discards the real input ZIP, queries the worker's current route, free capacity, queue/lane state, and recent transfer medians, and exits without submitting.

Optional overrides in `~/.outload/network.toml` (or `$OUTLOAD_HOME/network.toml`) use MiB (defaults shown):

```toml
unmetered = [] # e.g. ["en0/aa:bb:cc:dd:ee:ff"]
[metered]
single_mib = 5
hourly_mib = 30
[unknown]
single_mib = 30
hourly_mib = 100
```

Direct local prefixes and configured `interface/gateway-mac` networks (unless marked expensive/constrained by macOS) are exempt. On `metered` and `unknown` routes, each job enforces `single_mib` cumulatively across upload, logs, outputs, retries, and `resume`, plus a rolling `hourly_mib` cap shared across all jobs on the client.

When a guard blocks a transfer, `outload` exits `75` with JSON `status: "deferred"` (always inspect JSON, as a task itself can exit `75`). Oversized `exec` logs truncate to a 64 KiB tail within budget or report `logs: "deferred"`; explicit `logs ID` defers instead of truncating. Never retry a deferred transfer immediately:

- `submission: "not_submitted"` (upload blocked before sending) — safe to run elsewhere, or wait for `resume_condition`.
- `submission: "unknown"` — wait for `resume_condition`, then confirm or resend with `outload resume ID`.
- `delivery: "deferred"` (or deferred `logs ID` on an accepted job) — wait until `resume_condition` holds (a local/unmetered route, hourly budget recovery, or explicit user approval for `--allow-metered`), then run `resume_command` (before `expires_at` for outputs).

## Commands and retention

| Command | Behavior |
| --- | --- |
| `setup [options] HOST` | Install or update the worker and configure CPU budget, pressure thresholds, and retention TTLs. |
| `register HOST` | Save the default worker SSH alias on this client. |
| `context [-P NAME] [--json]` | Resolve current project settings and personal guidance offline. |
| `exec [options] -- COMMAND [ARG ...]` | Snapshot the worktree, run a noninteractive command, print logs, and deliver outputs. |
| `submit [options] -- COMMAND [ARG ...]` | Snapshot and submit asynchronously, printing the job ID. |
| `status ID` | Show job state, worker, CPU reservation, timestamps, digest, and transfer details. |
| `wait ID` | Wait for completion and return the task's exit code (`130` if cancelled). |
| `logs ID` | Print combined stdout and stderr collected so far. |
| `receive ID [NEW_DIR]` | Download, verify, and publish outputs (`--release` frees the worker copy afterwards). |
| `release ID` | Delete the finished job's result archive on the worker (idempotent). |
| `resume ID` | Check the original host and upload the saved input ZIP only if the job is missing. |
| `cancel ID` | Cancel a queued job or terminate a running command's process group. |
| `stats [TASK] [--project] [--limit N] [--host HOST]` | Report CPU, wall-time, and transfer summaries plus recent jobs as JSON (`TASK` filters by a recorded `task` label). |
| `probe [--route \| --notary-profile NAME] [--host HOST]` | Inspect SSH endpoints, local routing interface, CPU budget, and macOS session/signing state. |
| `gc [options] [--host HOST]` | Collect expired client and worker payloads (`--dry-run` previews reclaimable bytes). |

### Retention and garbage collection

Client input ZIPs are removed once acceptance is confirmed; worker input ZIPs are removed when the job finishes. Abandoned client inputs and implicit temporary output directories expire after 3 days, while explicit `--dest` directories and job measurements are kept.

Worker setup defaults to `--received-ttl 24h --unreceived-ttl 3d --workspace-ttl 14d --cache-ttl 14d` (`0` disables the corresponding expiry). Active or queued jobs protect their lane's workspace and cache.

Both client and worker sweep automatically on use (at most once every five minutes). Run `outload gc` (`--client-only` or `--worker-only`) for immediate cleanup. Pass `--older-than AGE` (with units `s`, `m`, `h`, or `d`) to override payload age, adding `--include-unreceived` to also shorten grace for unreceived results or unsent inputs. To prune idle lanes, combine `--older-than AGE` with `--prune-workspaces` and/or `--prune-cache` (preview first with `--dry-run`).

## Verification

Run individual suites with Python 3.11+ (`tests/cpu.py`, `tests/probe.py`, `tests/exec.py`, `tests/archive.py`, `tests/gc.py`, `tests/network.py`, `tests/reports.py`, `tests/context.py`, `tests/secret_env.py`), plus `tests/policy.py` and `tests/acceptance.py` (both accept `--host HOST` to test across two Macs. Add `--configured` on `acceptance.py` to preserve the worker's current setup policy). See [design notes (日本語)](docs/design.md) and [transfer benchmark (日本語)](docs/transfer-benchmark.md).
