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

Prefix noninteractive commands with `outload exec --`. Keep single tests and quick lints local; offload full test suites, clean builds, and jobs that compete across worktrees. Run target-device steps (installation, app launch, UI checks) on the target Mac.

```sh
outload exec -- cargo test --workspace
outload exec --output reports --dest ./coverage-result -- make coverage
outload exec --dry-run -- make test
```

`exec` snapshots the Git worktree root, runs in the caller's relative directory, prints combined command logs to stdout (or to stderr with `--json`), and returns the task's exit code. Failed commands publish no outputs. For asynchronous execution, pass the same input and execution options to `submit`, then collect with `wait ID`, `logs ID`, and `receive ID [NEW_DIR] [--release] [--json]` (`--dest`, `--keep`, `--json`, and `--preflight` are not accepted by `submit`).

If a connection drops, follow the diagnostic instead of re-running blindly: rerun elsewhere only when reported as not submitted, use `outload resume ID` when acceptance is uncertain (resends the frozen input only if absent), and continue an accepted job by its ID with `wait`, `logs`, and `receive`.

### Inputs and `outload.toml`

Git selects tracked and non-ignored files across the worktree, including uncommitted edits, while automatically omitting `.git`, `.outload`, `.env*`, `.npmrc`, `target`, and `node_modules`. An optional root `outload.toml` defines static project defaults:

```toml
[project]
exclude = [".work"]
preserve = [".work/compiler-cache"]
```

`[project]` also accepts `name` and `include`. On the CLI, `--exclude`, `--include`, and `--preserve` take Git-root-relative paths (`--include` overrides ancestor exclusions, except `.git`, `.outload`, `.env*`, and `.npmrc` remain blocked). Pass non-secret environment variables with `--env NAME=VALUE` or `--pass-env NAME`. Preview the exact file list offline with `exec --dry-run`.

### Lanes and CPU budget

Each `(client hostname, worktree root, lane)` gets a serial cached workspace on the worker (`--lane` defaults to `default`). Before each command, `outload` refreshes source files, clears declared `--output` paths, and retains real `target` and `node_modules` directories, `preserve` paths, and `OUTLOAD_CACHE`. Commands must still succeed with an empty cache.

When `--cpu` is omitted, the worker estimates CPU from the median of up to five recent successful runs of the same command (`100` = one busy core; initial default `100`). An idle worker always starts its first eligible job; additional concurrent jobs must fit the remaining budget, pass the macOS memory-pressure check, and satisfy optional `--min-free-gib` and `--max-load` setup thresholds. A job waiting only for CPU blocks smaller jobs from bypassing it after 30 seconds.

### Outputs and macOS sessions

`--output PATH` (repeatable, caller-relative) packages results on macOS as a `ditto` ZIP, preserving internal relative symlinks, executable modes, and bundle metadata. By default, outputs are published to a temporary directory kept for 3 days; `--dest NEW_DIR` writes permanently under an existing parent. `exec` releases the worker archive after delivery unless `--keep` is set.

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

Run individual suites locally (`tests/cpu.py`, `tests/probe.py`, `tests/exec.py`, `tests/archive.py`, `tests/gc.py`, `tests/network.py`), plus `tests/policy.py` and `tests/acceptance.py` (both accept `--host HOST` to test across two Macs; add `--configured` on `acceptance.py` to preserve the worker's current setup policy). See [design notes (日本語)](docs/design.md) and [transfer benchmark (日本語)](docs/transfer-benchmark.md).
