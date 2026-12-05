# outload

Run repository tasks on another Mac. Repositories on the same worker account share a CPU budget and queue. Your client freezes the input before upload, so you can edit the checkout, disconnect, or collect the result later.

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

**Workspace.** Jobs with the same requesting hostname, checkout path and lane share a stable worker directory and execute serially. A lane defaults to the task name. Before each command, outload refreshes source files and removes stale inputs and generated files, preserving unchanged file mtimes and existing real directories named `target` and `node_modules` in retained source directories. Package installation and lockfile validation remain your command's responsibility. Stage deliverables outside preserved cache directories when you need a fresh output for every job. Use `OUTLOAD_CACHE` for additional persistent files.

**Budget.** Set `cpu` to an initial estimate; the default is 100. A job reserves at most the worker's entire budget. Outload starts the first eligible job on an idle worker. Additional starts must fit the remaining budget and pass the pressure checks. macOS memory pressure protection is on by default. Optional `--min-free-gib` and `--max-load` setup thresholds apply to additional starts as well. A job waiting only for CPU can be bypassed for up to 30 seconds. A busy lane does not block jobs in other lanes. A task's own build flags control its internal parallelism.

**Measurements.** `outload stats TASK` shows the project's mean and maximum measured CPU for successful jobs and its 100 most recent jobs on the selected worker. Omit TASK for all projects. One fully occupied core measures 100. The worker measures CPU seconds of the reaped command and its accounted children, divided by command wall time, multiplied by 100. Upload, queueing and artifact packaging are outside that interval. History includes the requested estimate and terminal state; use comparable successful jobs to tune the TOML value. Reservations change when you edit the task definition.

## Commands and recovery

| Command | Behavior |
| --- | --- |
| `register HOST` | Save the default destination on this client. |
| `run TASK [--dest DIR]` | Submit, wait, print logs, and receive declared outputs. The default destination is the client job's artifacts directory. |
| `submit TASK` | Print the job ID after snapshotting and before sending. |
| `status ID` | Show state, worker, reservation, timestamps, input digest and transfer information. |
| `wait ID` | Return the task's exit code. Interrupting the wait leaves the job running. |
| `logs ID` | Print the worker's combined stdout and stderr so far. |
| `cancel ID` | Cancel a queued job or request termination of the running command's process group. Wait returns 130 for cancellation. |
| `resume ID` | Check the original host and resend the saved input only if the job is absent. |
| `receive ID NEW_DIR` | Download and verify the archive, then publish the directory. Retry a failed transfer with the same ID. |

A lost acceptance response does not require a new submission. After a worker restart the next request wakes the scheduler; a lost runner is recorded as interrupted. Use trusted commands and SSH accounts. Worker files and history persist under `~/.outload`; there is no automatic retention deadline.

Existing `outload.json` tasks and receipts are supported. TOML takes precedence. Legacy `slots` and `--capacity` values count whole cores (100 units each). Drain active jobs before upgrading a legacy worker with setup; prior jobs have no retrospective CPU measurements.

## Verification

Run `python3 tests/policy.py` and `python3 tests/acceptance.py`. Both accept `--host HOST` to exercise two Macs and reconfigure that test worker. Restore your desired policy with `outload setup HOST` afterwards. See [design notes (日本語)](docs/design.md).
