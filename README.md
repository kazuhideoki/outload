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
outload run example --dest ./example-result
outload stats example
```

Setup captures the worker account's login-shell PATH for task commands. It defaults to 100 CPU units per logical CPU. For example, `outload setup build-mac --cpu-budget 800` reserves at most eight cores' worth of estimated CPU for outload. Set `--host other-mac` on a single request to override the registered default. Saved jobs always use their original destination. Use `--host local` explicitly for local testing.

## Run a command without a task file

After setup and registration, prefix a noninteractive command with `outload exec --`.
Keep a single test or quick lint local. Offload full suites, clean builds and jobs
that compete with other worktrees. Prefer a repository's established workflow
when it prepares private inputs, signs or publishes results.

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

`--output` paths are relative to the invocation directory, and can be repeated.
For example, from `frontend/`, `--output dist --dest ./result` publishes
`frontend/result/dist` on the client. The destination must be new and its parent
must exist. The default is a temporary delivery retained for three days. Use
`--keep` to allow another receipt before worker expiry.

Place shared input exclusions in `[project].exclude` at the Git root.
Exec applies them from every subdirectory, then adds repeatable `--exclude`
patterns. Named tasks combine the project and task exclusions in their own config.
Promote private paths from existing task-specific exclusions before using exec.
Patterns match the relative path or its ancestors, using case-sensitive fnmatch.
Use `--dry-run` to list selected files, their total uncompressed size (including
link target text), outputs and defaults without a worker or client state.

Root-level commands can use an existing worker. Update the worker using
`outload setup HOST` with its current policy options to enable subdirectory
execution. If readiness fails before sending any bytes, exec reports
`NOT submitted`. If acceptance is uncertain, use the printed job ID with
`outload resume ID`. Once accepted, retry the interrupted wait, logs, receipt
or release operation shown by the CLI.

## Add a task

Create `outload.toml` in the directory where you run the CLI:

```toml
[project]
name = "my-service"

[tasks.test]
command = ["cargo", "test", "--locked"]
cpu = 250  # Expected average usage: about 2.5 busy cores
lane = "rust"
exclude = ["private-fixtures"]

[tasks.coverage]
command = ["./scripts/coverage"]
lane = "rust"
outputs = ["reports"]
```

Run `outload run test` from a shell or Make recipe. A worker task receives `OUTLOAD_EXECUTING=1` so a wrapper can select its local recipe. Nested submissions are rejected. Command arrays execute directly in the lane workspace.

**Inputs.** By default Git selects tracked and nonignored untracked files. Their current on-disk contents include uncommitted edits and omit deletions. The automatic selection skips Git metadata, dependency caches named `target` or `node_modules`, client state named `.outload`, and names beginning with `.env`. Use task-level `exclude` patterns for other private files. Relative links inside the checkout are preserved. External or absolute symlinks are rejected. Set `inputs = ["src", "Makefile"]` for an explicit file/directory allowlist. This mode includes hidden and Git-ignored descendants unless excluded. Submodules require explicit input selection.

**Workspace.** Jobs with the same requesting hostname, checkout path and lane share a stable worker directory and execute serially. A lane defaults to the task name. Before each command, outload refreshes source files and removes stale inputs and generated files, preserving unchanged file mtimes and existing real directories named `target` and `node_modules` in retained source directories. Package installation and lockfile validation remain your command's responsibility. Stage deliverables outside preserved cache directories when you need a fresh output for every job. Use `OUTLOAD_CACHE` for additional reusable files. Commands must be able to rebuild an empty workspace and, when cache collection is enabled, an empty cache. Declare deliverables as outputs or save them separately.

**Budget.** When CPU is omitted, the worker uses up to five successful runs with the same command key and valid measurements, newest submissions first. It rounds their median measured CPU to the nearest whole unit (halves round up, minimum 1). One sample is enough to increase or decrease the request. With no history it requests 100. An explicit `--cpu`, task `cpu` or legacy `slots` takes precedence. The first acceptance fixes the request for that job ID. Offline `exec --dry-run` shows the fallback of 100 for an implicit request. Update the worker with `outload setup HOST` and its current policy to enable automatic estimation. A job reserves at most the worker's entire budget. Outload starts the first eligible job on an idle worker. Additional starts must fit the remaining budget and pass the pressure checks. macOS memory pressure protection is on by default. Optional `--min-free-gib` and `--max-load` setup thresholds apply to additional starts as well. A job waiting only for CPU can be bypassed for up to 30 seconds. A busy lane does not block jobs in other lanes. A task's own build flags control its internal parallelism.

**Measurements.** Run `outload stats` for all projects on the selected worker, `outload stats --project` for the current project, or `outload stats TASK` for a task in that project. The JSON contains a successful-job `summary` and the 100 most recent accepted jobs. Use `--limit N` to change the size of `recent`. The summary covers all matching history and includes mean command wall time in seconds (`mean_elapsed`). The project filter uses the Git root. For a task, the nearest configuration between the current directory and the root selects the project. Update the worker with `outload setup HOST` using its current policy to enable extended history, filters and probe.

- Each job records its mode, task, execution directory and short command label. The label may include one positional argument of up to 80 ASCII letters, digits, underscores, periods, slashes or hyphens starting with neither a slash nor a hyphen. For example, `make check-ui` and `python3 tests/gc.py` appear by name. A plain positional value matching that pattern can appear in history. The full argument array is hashed with the client hostname, repository location and relative execution directory for exact matching across linked worktrees.
- Worker history retains input ZIP bytes, declared result ZIP bytes (zero for completed packaging without outputs), queue time until start or cancellation, total worker time from start to finish, and command wall time (`elapsed`). One fully occupied core measures 100. Measured CPU is accounted CPU seconds of the command and its children divided by command wall time, multiplied by 100. The job records the requested CPU, its source (`default`, `auto` or `explicit`) and the actual reservation once started.
- For jobs submitted by this client to this host, `recent` also includes preparation time through digest calculation, upload time through acceptance (including exec readiness), the SSH connection reported at submission, and the latest successful result download time and byte count. These measurements survive release and archive GC. Unobserved values, including upload time after a lost acknowledgement and client-only measurements on another client, are JSON `null`. Records created before the worker upgrade can lack the new fields' values.

Run `outload probe [--host HOST]` before a large transfer to inspect the current SSH endpoints, worker CPU budget and, on macOS, the local routing interface for the reported worker IP. The interface describes the route at probe time. For a proxied SSH connection the endpoint pair describes the final SSH hop. Normal submissions use their existing acknowledgement to record endpoints.

## Commands and recovery

Outload stores files with the `.zip` extension (case-insensitive) without recompressing them in input and result archives. Other regular files use DEFLATE. To enable this for results, update the worker with `outload setup HOST` using its existing policy options. When a task accepts source files directly, select them as inputs to avoid preparing a separate tar archive on the client.

| Command | Behavior |
| --- | --- |
| `exec [options] -- COMMAND [ARG ...]` | Run a noninteractive command from any Git worktree and receive its declared outputs. |
| `stats [TASK] [--project] [--limit N] [--host HOST]` | Show CPU and elapsed-time summaries and recent job measurements. |
| `probe [--host HOST]` | Inspect the current SSH route and configured worker CPU budget. |
| `register HOST` | Save the default destination on this client. |
| `run TASK [--dest DIR]` | Submit, wait, print logs, and receive declared outputs. The default destination is the client job's temporary artifacts directory (3 days). Pass `--dest DIR` for a permanent destination and `--keep` to leave the worker archive available after delivery. |
| `submit TASK` | Print the job ID after snapshotting and before sending. |
| `status ID` | Show state, worker, reservation, timestamps, input digest and transfer information. |
| `wait ID` | Return the task's exit code. Interrupting the wait leaves the job running. |
| `logs ID` | Print the worker's combined stdout and stderr so far. |
| `cancel ID` | Cancel a queued job or request termination of the running command's process group. Wait returns 130 for cancellation. |
| `resume ID` | Check the original host and resend the saved input only if the job is absent. |
| `receive ID [NEW_DIR]` | Download and verify the archive, then publish the directory. Retry with the same ID until release or expiry. Add `--release` to release after publication. |
| `release ID` | Release the finished job's worker archive. Retrying the same release succeeds. |
| `gc [--host HOST]` | Collect eligible client and worker payloads. Use `--dry-run` to preview logical bytes. |

### Storage and retention

The client removes its input ZIP after confirmed acceptance (including a matching digest on resume). The worker removes its input after the job becomes terminal. Jobs without declared outputs need no receipt. Jobs with declared outputs can return reports even when their command fails. Plain `receive` leaves the worker copy available. A successful publication by `run` automatically releases it, including reports from failed commands. With `--keep`, normal worker expiry still applies. If release loses its reply, retry `outload release ID` using the printed ID and the already published files.

Set worker result lifetimes with `outload setup HOST --received-ttl 24h --unreceived-ttl 3d` (defaults shown). The clocks start at the first confirmed receipt and job completion respectively. Zero disables the corresponding expiry. Explicit release stays immediate. Old worker records without output metadata are skipped by automatic sweeps. Explicit `gc` evaluates them using the unreceived expiry, and explicit `release` frees them immediately. Drain the old worker and finish existing transfers before upgrading.

On the client, abandoned input ZIPs expire after 3 days. Directories published by `run`, `exec`, or `receive` using the implicit destination expire 3 days after publication. Explicit destinations, older deliveries, logs, receipts and CPU history are retained. A repository that stages its own copies owns their cleanup.

Both ends sweep on use, at most once every five minutes, and the worker also sweeps while scheduling jobs. Idle hosts catch up on subsequent use. Explicit `gc` runs immediately. Select `--client-only` for offline cleanup or `--worker-only` to collect on the selected worker. `--older-than 24h` overrides the age for eligible payloads. Shortening the grace for unreceived results or unsent inputs also requires `--include-unreceived`. For example, `outload gc --worker-only --older-than 0 --include-unreceived --dry-run` previews removal of all unlocked terminal archives. Nonzero durations require a unit (s, m, h or d). Byte counts reflect file lengths for successfully processed jobs. A sweep reports individual job errors, continues with other jobs and returns a nonzero exit status for partial failure. Completed inputs and released results have no grace period. GC skips busy jobs and transfers.

Worker setup defaults to `--workspace-ttl 14d --cache-ttl 0`. A queued or running job protects both directories for its lane. Other lanes expire from their most recent job timestamp. Zero disables the corresponding expiry. Workers with older policies retain both directories until setup configures a lifetime. On upgrade, review existing uses of `OUTLOAD_CACHE` before enabling its expiry. Each setup applies the supplied options and defaults.

Update the worker with `outload setup HOST` before using explicit lane pruning. To preview pruning caches idle for at least seven days, run `outload gc --worker-only --prune-cache --older-than 7d --dry-run`. Remove `--dry-run` to collect them. Use `--prune-workspaces` for workspaces, or combine both flags. Each flag requires an explicit age. Zero selects every inactive lane of the requested kind. Directories without job history are eligible only with the matching prune flag, using their directory modification time. The same command also applies the specified age to eligible job payloads. Review the full dry-run report before pruning. An age override alone leaves lane lifetimes in effect.

Automatic sweeps move expired directories to worker trash and delete them in a background process. Interrupted deletions are retried on later sweeps. Explicit GC deletes synchronously and includes eligible lane counts and logical bytes in its report. A busy trash entry is left to its current collector.

A lost acceptance response does not require a new submission. After a worker restart the next request wakes the scheduler; a lost runner is recorded as interrupted. Use trusted commands and SSH accounts. Worker data and history live under `~/.outload`.

Existing `outload.json` tasks and receipts are supported. TOML takes precedence. Legacy `slots` and `--capacity` values count whole cores (100 units each). Drain active jobs before upgrading a legacy worker with setup; prior jobs have no retrospective CPU measurements.

## Verification

Run `python3 tests/cpu.py` for automatic CPU estimation and `python3 tests/probe.py` for route selection. Run `python3 tests/exec.py` for ad-hoc execution and simulated SSH recovery. Run `python3 tests/archive.py` for input and result compression coverage. Run `python3 tests/gc.py` for local retention and fault-injection coverage. Run `python3 tests/policy.py` and `python3 tests/acceptance.py`. Both accept `--host HOST` to exercise two Macs and reconfigure that test worker. Restore your desired policy with `outload setup HOST` afterwards. See [design notes (日本語)](docs/design.md).
