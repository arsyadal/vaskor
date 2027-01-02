# Vaskor

A native coding agent harness written in Blood. Vaskor runs one agent, streams responses, gates a read-only workspace tool, persists local sessions, runs a shared local daemon with reconnectable event streaming (v0.3), executes bounded multi-agent schedules in isolated worker workspaces (v0.4), and integrates worker outputs transactionally with durable checkpoints and explicit crash recovery (v0.5). v1.0 production readiness is next on the roadmap.

## Build and run offline

Use Blood **0.0.28** and Clang 16+. The package manifest pins the compiler.

```sh
blood build -o ./vaskor
./vaskor run "Say hello"
./vaskor run --allow-list "List the workspace"
```

The default `mock` provider is deterministic and does not call an AI model or use the network. Pass `--allow-list` to exercise its one built-in tool: it lists up to 64 visible names in the current directory without reading contents or walking subdirectories.

To inspect a saved session, copy the UUID from the `session:` path and pass it to `./vaskor session show UUID`. The command prints formatted JSON to stdout. It does not modify the record, resume the session, or contact a provider.

Run `./vaskor tui` for an interactive, line-based menu. Choose `1` to run a mock prompt, `2` to inspect a saved session by UUID, or `q` to quit. Press Enter after each choice. Workspace listing is denied unless you answer `y` for that run. The menu has no live provider option.

## Run with OpenAI

Set `OPENAI_API_KEY` in your environment, install curl **8.3+**, and choose a model you can access that supports the Chat Completions API. If using `--allow-list`, choose one that also supports function calling through that endpoint.

```sh
./vaskor run --provider openai --model YOUR_MODEL "Suggest a test plan"
```

Live mode sends your prompt to OpenAI. With `--allow-list`, it can also send visible names from the current directory once. No shell command, file-reading tool, or workspace write tool is exposed. Model output goes to stdout. A session path is printed to stderr; the JSON record under `~/.vaskor/sessions/` can contain the prompt, response, and tool result. Keep those records private. Interruptions are not automatically resumed.

## Try the experimental local daemon

Run `./vaskor daemon serve` in a dedicated terminal. In another terminal in the project directory:

```sh
./vaskor daemon ping
session_id=$(./vaskor daemon submit "Say hello offline")
./vaskor daemon attach "$session_id"
./vaskor session show "$session_id"
./vaskor daemon stop
```

Submission is offline and the daemon owns the accepted run after the client disconnects. `daemon attach [--after SEQ] ID` subscribes to an active or completed session's event stream without re-running the model or tools; detaching leaves an active run intact. This experiment does not run live providers or tools and does not survive the daemon itself crashing. See the [daemon protocol](docs/daemon.md) for details.

## Run a bounded multi-agent schedule and integrate transactionally (v0.4–v0.5)

```sh
./vaskor schedule run --max-workers 2 workload.json
./vaskor schedule integrate --check "true" SCHEDULE_ID
./vaskor schedule status SCHEDULE_ID
./vaskor schedule resolve SCHEDULE_ID --abort
```

Each task runs in its own private isolated workspace under `~/.vaskor/schedules/<id>/workspaces/<task>/` without modifying the main checkout. `schedule integrate` stages non-conflicting worker changes, validates `--check` inside staging, records atomic checkpoints in `integration.json`, and requires explicit `schedule resolve` after any interrupted or uncertain publish. See [docs/schedule.md](docs/schedule.md) and [docs/integration.md](docs/integration.md).

## Develop

```sh
blood check
blood test
blood lint
blood build -o ./vaskor
python3 tests/acceptance.py ./vaskor
python3 tests/daemon_acceptance.py ./vaskor
python3 tests/schedule_acceptance.py ./vaskor
python3 tests/integration_acceptance.py ./vaskor
```

The acceptance tests use temporary homes and an offline transport fixture; no API key or network call is needed. See the [v0.1 design](docs/design.md) for the runtime and safety boundaries, and the [v0.1 to v1.0 roadmap](docs/roadmap.md) for planned milestones. Licensed under [MIT](LICENSE).
