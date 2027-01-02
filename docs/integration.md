# v0.5 transactional integration and crash recovery

`vaskor schedule integrate [--check CMD] SCHEDULE_ID` integrates completed worker outputs from an isolated v0.4 schedule into the target workspace transactionally, recording durable atomic checkpoints at `~/.vaskor/schedules/<id>/integration.json`.

## Phases and invariants

1. **Conflict detection**: If two workers in the schedule modified the same relative path, integration fails before modifying the target workspace and records `state: "failed"`.
2. **Staging (`state: "staging"`)**: Visible regular files from the target workspace are snapshotted into a private `stage/` directory (`0700`) and all worker candidate files are applied there first.
3. **Validation (`state: "validated"` or `"failed"`)**: If `--check CMD` is provided, it runs inside `stage/`. Any non-zero exit records `state: "failed"` and leaves the target workspace completely unchanged.
4. **Publish (`state: "publishing"` -> `"committed"`)**: The durable `"publishing"` checkpoint is written atomically before any target file is touched; each staged file is then published atomically via `write_atomic` before recording `"committed"`.

## Crash recovery and explicit resolution

- Re-running `vaskor schedule integrate <id>` on an already-`committed`, `resolved_committed`, or `aborted` schedule is refused so side effects are never silently repeated.
- If a prior run crashed after `"staging"`, `"validated"`, or `"publishing"`, restart refuses to publish partial changes or silently repeat uncertain side effects. A crash during `"publishing"` transitions the checkpoint to `"uncertain"`.
- Inspect checkpoints with `vaskor schedule status SCHEDULE_ID`, and resolve interrupted/uncertain checkpoints explicitly with `vaskor schedule resolve SCHEDULE_ID --abort` or `vaskor schedule resolve SCHEDULE_ID --commit`.
