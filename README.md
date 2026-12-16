# outload

Run repository tasks on another Mac. Repositories on the same worker account share a CPU budget and queue. Your client freezes the input before upload, so you can edit the checkout, disconnect, or collect the result later.

![outload overview: a client Mac freezes repository inputs and sends them over SSH; the worker Mac shares one CPU budget across repositories, queues jobs that do not fit, runs them in cached lanes, and returns logs and outputs](docs/assets/overview.svg)

## Quick start

Both Macs need Python 3.11+ and SSH access. Put this checkout's executable on the requesting Mac's PATH, install the worker, then register your usual destination:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/outload" ~/.local/bin/outload
export PATH="$HOME/.local/bin:$PATH"
outload setup build-mac
outload register build-mac
outload exec --output report.md -- cp README.md report.md
outload stats --project
```

Setup captures the worker account's login-shell PATH for task commands. It defaults to 100 CPU units per logical CPU. For example, `outload setup build-mac --cpu-budget 800` reserves at most eight cores' worth of estimated CPU for outload. Set `--host other-mac` on a single request to override the registered default. Saved jobs always use their original destination. Use `--host local` explicitly for local testing.

## Run a command without a task file

After setup and registration, prefix a noninteractive command with `outload exec --`.
Keep a single test or quick lint local. Offload full suites, clean builds and jobs
that compete with other worktrees. Run target-device operations (installation, UI checks, and startup) on the requested device.

```sh
outload exec -- cargo test --workspace
outload exec --output reports --dest ./coverage-result -- make coverage
outload exec --dry-run -- make test
```

Exec snapshots the Git worktree root and runs in the caller's relative directory.
An empty lane must have the tools and inputs needed by the command. Each worktree
shares a default lane. The worker estimates CPU from matching successful runs, starting at 100 units. Use `--lane` or `--cpu`
to override. Argument boundaries are preserved, including a command's own `--`.
The client prints the combined command log to stdout after completion and the
job ID, outcome and artifact destination to stderr. A task exit code is returned
after successful transport. Use the diagnostic, not the exit code, to decide how to recover.
If the artifact is published but the local receipt cannot be saved, the client
reports the usable path and returns an error without confirming worker delivery.
JSON reports `delivery: "published"`, `receipt_saved: false` and the output paths.
Do not download again into that directory. If a local receipt entry cannot be
read, `status` still reports the worker state, with `received: false` and
`receipt_status: "unreadable"`; this does not imply the outputs are missing.

`--output` paths are relative to the invocation directory, and can be repeated.
For example, from `frontend/`, `--output dist --dest ./result` publishes
`frontend/result/dist` on the client. The destination must be new and its parent
must exist. The default is a temporary delivery retained for three days. Use
`--keep` to allow another receipt before worker expiry.

Use a Git worktree with or without a root `outload.toml`. It may contain static project settings:

```toml
[project]
exclude = [".work"]
preserve = [".work/compiler-cache"]
```

Git selects tracked and nonignored files, including local edits. Add an ignored input with
`--include .work/build-info.json`. Include and preserve paths are root-relative. An explicit
include overrides a matching ancestor exclusion for that subtree. Other nested exclusions
still apply. Git metadata, .env* files, .npmrc and .outload are excluded. Inspect the actual
selection offline with `exec --dry-run`. Supply non-secret settings using `--env NAME=value`
or `--pass-env NAME`. Queued jobs retain their frozen inputs until acceptance.

Use the same command after `submit` for asynchronous execution, then `wait ID` and
`receive ID --json`. With `exec --json`, command logs go to stderr. The JSON response
contains the job ID, exit code and absolute paths in `outputs`. Failed commands publish
no artifacts. The default delivery is temporary and GC-managed; an explicit `--dest`
is permanent and must be new. Deploy a verified file from its returned path.

The worker uses the account's macOS login session when available, including while
the screen is locked. With no login session it runs in the worker context unless
`--require-login-session` was requested. `probe` reports login-session availability
and visible Developer ID identities. `probe --notary-profile NAME` checks access to
that profile separately. Credentials remain on the executing device. Visibility is
a preflight observation; the signing command still verifies its own result.

Mac results use a ditto ZIP. Internal relative symlinks, executable modes and macOS
bundle metadata can be transported. The receiver validates paths before publishing to
a new directory. Verify app signatures and identity using the project's own install command.

Worktrees share a serial lane per requesting hostname, checkout path and lane name.
A fresh job refreshes its sources and retains real `target`, `node_modules` directories
and explicitly preserved caches. Incoming source files take precedence. Generated
declared outputs are cleared before running a command. The job must work with an empty cache.

**Budget.** When CPU is omitted, the worker uses up to five successful runs with the same command key and valid measurements, newest submissions first. It rounds their median measured CPU to the nearest whole unit (halves round up, minimum 1). One sample is enough to increase or decrease the request. With no history it requests 100. An explicit `--cpu` takes precedence. The first acceptance fixes the request for that job ID. Offline `exec --dry-run` shows the fallback of 100 for an implicit request. Update the worker with `outload setup HOST` and its current policy to enable automatic estimation. A job reserves at most the worker's entire budget. Outload starts the first eligible job on an idle worker. Additional starts must fit the remaining budget and pass the pressure checks. macOS memory pressure protection is on by default. Optional `--min-free-gib` and `--max-load` setup thresholds apply to additional starts as well. A job waiting only for CPU can be bypassed for up to 30 seconds. A busy lane does not block jobs in other lanes. A task's own build flags control its internal parallelism.

**Measurements.** Run `outload stats` for all projects on the selected worker, `outload stats --project` for the current project, or `outload stats TASK` for a task in that project. The JSON contains a successful-job `summary` and the 100 most recent accepted jobs. Use `--limit N` to change the size of `recent`. The summary covers all matching history and includes mean command wall time in seconds (`mean_elapsed`). The project filter uses the Git root. Project settings are read at the worktree root. Update the worker with `outload setup HOST` using its current policy to enable extended history, filters and probe.

- Each job records its mode, task, execution directory and short command label. The label may include one positional argument of up to 80 ASCII letters, digits, underscores, periods, slashes or hyphens starting with neither a slash nor a hyphen. For example, `make check-ui` and `python3 tests/gc.py` appear by name. A plain positional value matching that pattern can appear in history. The full argument array is hashed with the client hostname, repository location and relative execution directory for exact matching across linked worktrees.
- Worker history retains input ZIP bytes, declared result ZIP bytes (zero for completed packaging without outputs), queue time until start or cancellation, total worker time from start to finish, and command wall time (`elapsed`). One fully occupied core measures 100. Measured CPU is accounted CPU seconds of the command and its children divided by command wall time, multiplied by 100. The job records the requested CPU, its source (`default`, `auto` or `explicit`) and the actual reservation once started.
- For jobs submitted by this client to this host, `recent` also includes preparation time through digest calculation, upload time through acceptance (including exec readiness), the SSH connection reported at submission, and the latest successful result download time and byte count. These measurements survive release and archive GC. Unobserved values, including upload time after a lost acknowledgement and client-only measurements on another client, are JSON `null`. Records created before the worker upgrade can lack the new fields' values.

Run `outload probe [--host HOST]` before a large transfer to inspect the current SSH endpoints, worker CPU budget and, on macOS, the local routing interface for the reported worker IP. The interface describes the route at probe time. For a proxied SSH connection the endpoint pair describes the final SSH hop. Normal submissions use their existing acknowledgement to record endpoints.

## Network-aware execution

Use one SSH alias per worker account. Configure direct-link preference and LAN or VPN fallback in OpenSSH, keeping the same verified host key across paths. Each outload SSH session disables socket sharing and uses server keepalives. A new connection can take another route. Update workers first with their existing setup policy. Older clients can still submit, but only updated clients enforce the following limits. A new client requires a v2 worker for guarded transfers.

```sh
outload probe --route
outload exec --preflight --json --output dist -- make build
outload exec --json --output dist -- make build
```

Normally run exec directly. Preflight creates and discards a real input ZIP, queries the selected worker once and never submits. Compare candidates with --host. The response includes the actual ZIP size, current route, free reservation units, queue and lane state, and up to five successful samples with the same command key and output-presence flag. It reports median worker time, cores, log and result sizes, and historical transfer estimates when available. Cache warmth, environment and specific output names can vary. An estimate is advisory. The agent chooses the execution host. Use --dry-run for offline file selection.

The client checks the connection again before each upload, log and result stream, including retries. The worker waits for permission before sending payloads. Confirmed direct local prefixes are exempt. For Tailscale the client checks the current peer endpoint and its underlying route when available. On macOS a small Network.framework helper is compiled on first use under the client state directory. It checks the requested interface on each observation. A missing toolchain or ambiguous interface leaves the cost unknown. Missing evidence defaults to unknown. Route observations can change mid-stream, particularly inside a VPN. No strict carrier billing guarantee is possible.

Optional overrides in ~/.outload/network.toml (or under OUTLOAD_HOME) use MiB. Defaults are shown below. Only register a known fixed-price network using its physical interface and default gateway MAC as printed by arp. Expensive or constrained paths take precedence over that list.

```toml
unmetered = [] # e.g. ["en0/aa:bb:cc:dd:ee:ff"]
[metered]
single_mib = 5
hourly_mib = 30
[unknown]
single_mib = 30
hourly_mib = 100
```

The single limit applies to the job ID across processes, including resume, logs, receive and retries. Upload, log and result bytes on metered and unknown paths share that job total. The current class selects the cap. Local and explicitly unmetered transfers are exempt. Each limited class also has a rolling hour shared across jobs, repositories and workers using the client state directory. Payload reservations are atomic and count failed attempts at full size. SSH overhead, control messages and traffic unrelated to payloads are excluded. Rates use recent successful transfers of at least 1 MiB. Detailed transfer records expire after 30 days on subsequent transfers. A cumulative byte count per limited job survives that cleanup. History from before job IDs were recorded still counts toward the hourly limit. Update all clients sharing a state directory together before using this ledger format.

- Before sending, exec compares input plus estimated returns with both limits. Submit checks the upload alone. Unknown result size is checked again before receipt. Oversized exec logs are reduced to a tail of at most 64 KiB within budget. When no bytes remain, exec reports `logs: "deferred"`, the task exit code, `logs_resume_condition` and `logs_command`. Explicit logs requests defer instead of truncating.
- Exit 75 with JSON status `deferred` means a guard intervened. Inspect JSON because a task can itself exit 75. Only `submission: not_submitted` permits a fresh execution elsewhere. With `unknown`, use resume on the same ID. With `accepted`, continue that job. Resume confirms or sends the frozen input, then use wait and receive.
- With `delivery: deferred`, the task can have succeeded. Check `resume_condition` first. Never immediately replay a deferred operation. Wait for a local or unmetered route, sufficient hourly budget if applicable, or explicit user approval for an override. Then use `resume_command` before `expires_at` (Unix seconds, null for no configured expiry). Waiting alone cannot reset the job limit. No automatic release happens on deferral. Check the publication directory before retrying a failed acknowledgment.
- Stay within budget by postponing transfers or choosing another suitable execution strategy. Only use --allow-metered with explicit user approval for that invocation. It overrides both limited classes and still records transfers. Never automatically retry a guard with the override.

Run `python3 tests/network.py` for simulated budget and interruption coverage.

## Commands and recovery

| Command | Behavior |
| --- | --- |
| `exec [options] -- COMMAND [ARG ...]` | Run a noninteractive command from any Git worktree and receive its declared outputs. |
| `stats [TASK] [--project] [--limit N] [--host HOST]` | Show CPU and elapsed-time summaries and recent job measurements. |
| `probe [--host HOST]` | Inspect the current SSH route and configured worker CPU budget. |
| `register HOST` | Save the default destination on this client. |
| `submit [options] -- COMMAND` | Print the job ID after snapshotting and before sending. |
| `status ID` | Show state, worker, reservation, timestamps, input digest and transfer information. |
| `wait ID` | Return the task's exit code. Interrupting the wait leaves the job running. |
| `logs ID` | Print the worker's combined stdout and stderr so far. |
| `cancel ID` | Cancel a queued job or request termination of the running command's process group. Wait returns 130 for cancellation. |
| `resume ID` | Check the original host and resend the saved input only if the job is absent. |
| `receive ID [NEW_DIR]` | Download and verify the archive, then publish the directory. Retry with the same ID until release or expiry. Add `--release` to release after publication. |
| `release ID` | Release the finished job's worker archive. Retrying the same release succeeds. |
| `gc [--host HOST]` | Collect eligible client and worker payloads. Use `--dry-run` to preview logical bytes. |

### Storage and retention

The client removes its input ZIP after confirmed acceptance (including a matching digest on resume). The worker removes its input after the job becomes terminal. Jobs without declared outputs need no receipt. Plain `receive` leaves the worker copy available. A successful publication by `exec` automatically releases it. With `--keep`, normal worker expiry still applies. If release loses its reply, retry `outload release ID` using the printed ID and the already published files.

Set worker result lifetimes with `outload setup HOST --received-ttl 24h --unreceived-ttl 3d` (defaults shown). The clocks start at the first confirmed receipt and job completion respectively. Zero disables the corresponding expiry. Explicit release stays immediate. Old worker records without output metadata are skipped by automatic sweeps. Explicit `gc` evaluates them using the unreceived expiry, and explicit `release` frees them immediately. Drain the old worker and finish existing transfers before upgrading.

On the client, abandoned input ZIPs expire after 3 days. Directories published by `exec` or `receive` using the implicit destination expire 3 days after publication. Explicit destinations, older deliveries, logs, receipts and CPU history are retained. A repository that stages its own copies owns their cleanup.

Both ends sweep on use, at most once every five minutes, and the worker also sweeps while scheduling jobs. Idle hosts catch up on subsequent use. Explicit `gc` runs immediately. Select `--client-only` for offline cleanup or `--worker-only` to collect on the selected worker. `--older-than 24h` overrides the age for eligible payloads. Shortening the grace for unreceived results or unsent inputs also requires `--include-unreceived`. For example, `outload gc --worker-only --older-than 0 --include-unreceived --dry-run` previews removal of all unlocked terminal archives. Nonzero durations require a unit (s, m, h or d). Byte counts reflect file lengths for successfully processed jobs. A sweep reports individual job errors, continues with other jobs and returns a nonzero exit status for partial failure. Completed inputs and released results have no grace period. GC skips busy jobs and transfers.

Worker setup defaults to `--workspace-ttl 14d --cache-ttl 14d`. A queued or running job protects both directories for its lane. Other lanes expire from their most recent job timestamp. Zero disables the corresponding expiry. Workers with older policies retain both directories until setup configures a lifetime. On upgrade, review existing uses of `OUTLOAD_CACHE` before enabling its expiry. Each setup applies the supplied options and defaults.

Update the worker with `outload setup HOST` before using explicit lane pruning. To preview pruning caches idle for at least seven days, run `outload gc --worker-only --prune-cache --older-than 7d --dry-run`. Remove `--dry-run` to collect them. Use `--prune-workspaces` for workspaces, or combine both flags. Each flag requires an explicit age. Zero selects every inactive lane of the requested kind. Directories without job history are eligible only with the matching prune flag, using their directory modification time. The same command also applies the specified age to eligible job payloads. Review the full dry-run report before pruning. An age override alone leaves lane lifetimes in effect.

Automatic sweeps move expired directories to worker trash and delete them in a background process. Interrupted deletions are retried on later sweeps. Explicit GC deletes synchronously and includes eligible lane counts and logical bytes in its report. A busy trash entry is left to its current collector.

A lost acceptance response does not require a new submission. After a worker restart the next request wakes the scheduler; a lost runner is recorded as interrupted. Use trusted commands and SSH accounts. Worker data and history live under `~/.outload`.


## Verification

Run `python3 tests/cpu.py` for automatic CPU estimation and `python3 tests/probe.py` for route selection. Run `python3 tests/exec.py` for ad-hoc execution and simulated SSH recovery. Run `python3 tests/archive.py` for input and result compression coverage. Run `python3 tests/gc.py` for local retention and fault-injection coverage. Run `python3 tests/policy.py` and `python3 tests/acceptance.py`. Both accept `--host HOST` to exercise two Macs and reconfigure that test worker. Use `tests/acceptance.py --configured --host HOST` to keep its current policy. Restore your desired policy with `outload setup HOST` afterwards. See [design notes (日本語)](docs/design.md).
