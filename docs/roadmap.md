# Vaskor roadmap: v0.1 to v1.0

Vaskor is a native coding agent harness written in Blood. The CLI and TUI are interfaces to the same runtime. The long-term goal is safe parallel execution: isolate each agent's workspace, validate its changes before integration, and recover without blindly replaying side effects.

This is a plan, not a release schedule. The v0.2 preview builds on v0.1. Targets from v0.3 onward are proposals and may change as we test them.

| Milestone | Scope | Exit criteria |
| --- | --- | --- |
| **v0.1: Single-agent runtime** (preview on `main`) | Native CLI, offline mock, OpenAI streaming, one explicitly authorized read-only workspace tool, and local JSON sessions. See the [v0.1 design](design.md). | A native binary runs offline and persists a session. CI exercises permission boundaries and incremental streaming with a fixture. A real OpenAI smoke test is still unverified. |
| **v0.2: Session inspection, TUI, and tool execution** (preview on `main`) | `vaskor session show <id>`, an offline `vaskor tui` menu, and a shared workspace tool entry point that enforces authorization before listing. | A user can inspect a saved session offline. CLI and TUI use the same runtime and enforce the same tool policy. Tests verify denied requests do not produce a tool result. |
| **v0.3: Shared daemon and persistent sessions** (preview on `main`) | The [local daemon](daemon.md) accepts offline mock submissions, streams ordered events to `daemon attach` / `subscribe` clients with `after` cursors, and finishes runs after disconnect. | Two CLI clients reuse one daemon. Detaching a client leaves a streaming run intact. Reopening a completed session does not re-run the model or its tools. |
| **v0.4: Multi-agent scheduling and workspace isolation** | Add a bounded scheduler and isolated workspaces for workers by default. Define dependency ordering and cancellation. | Two agents modifying the same path cannot overwrite each other's work or the main checkout. A scripted workload reproduces scheduling decisions without assuming deterministic model output. |
| **v0.5: Transactional integration and crash recovery** | Stage worker changes, validate checks and conflicts, and record durable integration checkpoints. Treat uncertain side effects as requiring explicit resolution. | A failed validation leaves the target unchanged. Crash-injection tests demonstrate that restart neither publishes partial changes nor silently repeats uncertain side effects. |
| **v1.0: Production readiness** | Stabilize the CLI, session format, and daemon protocol. Verify install and upgrade paths on macOS and Linux. Publish reproducible benchmarks against jcode. | Document compatibility and limits. Measure startup, memory, and parallel throughput under matched workloads and publish methodology and results, without assuming a performance win. |

## Next task

Design and implement the v0.4 bounded multi-agent scheduler and isolated worker workspaces. Session inspection and `daemon attach` are not session resume. Before a v1.0 release, finish the v0.4 and v0.5 gates, verify a real-provider smoke test, and validate clean installs and upgrades with release artifacts on supported platforms.
