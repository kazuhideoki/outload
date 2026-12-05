# outload

Outload is a project for moving resource-intensive tasks from the Mac you are using to another Mac. Builds, tests, and data-processing jobs from different repositories share the execution Mac's capacity. The requesting Mac can disconnect and collect the result later using the same job ID.

**Status:** Initial design. The CLI, scheduler, and transport are still to be implemented.

## How a job fits together

1. A repository defines a task: its inputs, command, expected outputs, and requested slots (one by default).
2. The client freezes the inputs and submits the job to a selected Mac. All participating repositories on that Mac share one queue.
3. The worker starts the job when it can reserve the slots and the required workspace. Each job retains its exit status, logs, and declared artifacts.
4. The client retrieves the result. Repository-specific steps can then verify, install, or publish the artifacts.

For example, on a three-slot worker, a two-slot build can run alongside a one-slot test from another repository. If they share a writable workspace, one waits. A busy worker keeps the job queued so the requesting Mac stays available.

See the [design notes (日本語)](docs/design.md) for the scheduling rules, integration boundary, and first acceptance scenario.
