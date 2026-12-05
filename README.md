# outload

Run a repository task on another Mac and collect the result later. All participating repositories on a worker account share a slot budget. The client snapshots the selected files, so editing a waiting job's source or disconnecting the client does not change its input.

## Quick start

Both Macs need Python 3.11 or newer. Configure an SSH host alias with key-based access to your worker. The remote account must be able to run `python3` and your project's build tools in a noninteractive SSH session.

From the outload checkout, put the executable on your PATH and install the worker:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/outload" ~/.local/bin/outload
export PATH="$HOME/.local/bin:$PATH"
outload setup build-mac --capacity 3
```

Setup installs the worker under `~/.outload/bin`. Running setup again updates it and sets the scheduling policy. The scheduler starts on demand and exits when the queue is empty. Use the same SSH account for all repositories that should share a budget.

To try the complete loop, run these commands in the outload checkout. Its example task copies README.md to a declared artifact.

```sh
job=$(outload submit example --host build-mac)
outload wait "$job"
outload logs "$job"
outload receive "$job" ./example-result
```

## Add a repository

Place an `outload.json` in the directory where you will submit tasks:

```json
{
  "tasks": {
    "test": {
      "command": ["make", "test"],
      "inputs": ["Makefile", "src", "tests"],
      "exclude": ["*.env", "tests/private"],
      "outputs": ["reports"],
      "slots": 2,
      "lane": "build"
    }
  }
}
```

- **command** is an argument array executed in a fresh directory containing the frozen inputs. For a pipeline or a multi-step build, reference a repository script in the input list.
- **inputs** lists literal relative files and directories, including any required untracked files. Directory entries include hidden files. Explicitly exclude credentials and private data. Exclude patterns use Python's case-sensitive fnmatch against repository-relative paths. Git metadata is skipped and symbolic links are rejected.
- **outputs** lists relative files or directories to return. An empty list is valid. Missing declared outputs fail a successful command; after command failure any available outputs are collected. Read the log for collection errors.
- **slots** defaults to 1. A worker reserves the smaller of the request and its capacity. This controls concurrent admission; use the task's own options to limit compiler or test parallelism.
- **lane** defaults to the task name. Tasks sharing the same submitting hostname, checkout path, and lane run serially. They can reuse a persistent directory via `OUTLOAD_CACHE`; their source and output directories are fresh for every job. Commands receive `OUTLOAD_JOB_ID` as well.

## Operate and recover

| Command | Behavior |
| --- | --- |
| `submit TASK --host HOST` | Prints the job ID after freezing inputs and before uploading. Runs independently after acceptance. |
| `status ID` | Reports state, timestamps, input digest and byte count, preparation and transfer timing, and the latest receipt. |
| `wait ID` | Waits for completion and returns the command's exit status. Ctrl-C stops the client wait. |
| `resume ID` | Checks the original host and uploads the saved snapshot only if the job is absent. The same ID and input resolve to the same job. Use this after an upload interruption or a missing acknowledgment. |
| `logs ID` | Prints the worker's combined stdout and stderr so far, including failures. |
| `receive ID NEW_DIRECTORY` | Retrieves and verifies the ZIP entries before publishing a result directory. Retry after interruption or collect another copy to a new directory. |

States are `queued`, `running`, `succeeded`, `failed`, and `interrupted`. After a worker shutdown the next request wakes the scheduler. A previously running task whose runner disappeared is marked interrupted; submit a new job to explicitly repeat it. Receipts, inputs, logs, caches, and results persist under `~/.outload`; this version has no automatic retention period. The local client and test worker state location can be overridden with `OUTLOAD_HOME`.

The oldest eligible job gets capacity first. Younger jobs can use spare slots or independent lanes while an older job is blocked. After 30 seconds of waiting, a blocked job holds back younger jobs until it can start. To delay launches when the worker is busy outside outload, configure optional host thresholds:

```sh
outload setup build-mac --capacity 3 --min-free-gib 10 --max-load 8 --pause-on-memory-pressure
```

These options gate new starts based on available disk, one-minute load average, and macOS memory pressure respectively. Omitted thresholds are disabled. Already running commands continue. A busy or unreachable worker never falls back to the requesting Mac.

## Verification

Run `python3 tests/acceptance.py` for an isolated local run. Use `python3 tests/acceptance.py --host build-mac` on a test worker to exercise SSH, two repositories, shared capacity, lane exclusion, immutable inputs, failed jobs, and recovery after a lost acknowledgment or truncated result transfer. The SSH acceptance test installs the worker and configures its capacity to three.

Outload executes commands as the selected worker account. Use it with trusted repositories and trusted clients. See the [design notes (日本語)](docs/design.md) for the integration boundary and transport decision.
