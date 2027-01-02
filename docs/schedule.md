# v0.4 bounded scheduler and isolated worker workspaces

`vaskor schedule run [--max-workers N] WORKLOAD_JSON` executes a scripted multi-agent workload offline with bounded concurrency (`--max-workers 1..8`, default `2`) and per-worker isolated workspaces by default.

## Workload validation

The workload JSON (`schema_version: 1`, max 256 KiB, 1–64 tasks) is validated before any worker starts:

- Every task ID must be unique and match `[a-z0-9][a-z0-9_-]{0,63}`.
- Every `depends_on` target must exist, cannot be self-referential, and the dependency graph must be acyclic (verified with a topological pass).
- Optional `write_path` must be a safe relative path without leading/trailing `/`, `..`, backslashes, control characters, or hidden segments (such as `.git/...`).

## Workspace isolation and scheduling

Each started worker gets its own private directory under `~/.vaskor/schedules/<schedule_id>/workspaces/<task_id>/` (mode `0700`) populated with a bounded snapshot of visible regular files from the main workspace root (never following symlinks and never copying hidden files). All task writes target only that isolated workspace; two parallel workers modifying the same relative path cannot overwrite each other's files or the main checkout.

Workers pull ready tasks whose dependencies are all `completed`. Pre-cancelled tasks (`cancel: true`) and tasks whose dependency failed or was cancelled are marked `cancelled` without starting or creating a workspace. Every `started`, `completed`, `failed`, and `cancelled` decision is recorded in sequence order in `~/.vaskor/schedules/<schedule_id>/schedule.json` and printed to stdout.

This milestone does not integrate worker outputs back into the main checkout; transactional staging, validation, and crash-safe integration belong to v0.5.
