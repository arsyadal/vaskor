# Vaskor roadmap: v0.1 to v1.0

Vaskor is a native coding agent harness written in Blood. The CLI and the planned TUI are interfaces to the same runtime. The long-term goal is safe parallel execution: isolate each agent's workspace, validate its changes before integration, and recover without blindly replaying side effects.

This is a plan, not a release schedule. Only the v0.1 preview is implemented. Targets from v0.2 onward are proposals and may change as we test them.

| Milestone | Scope | Exit criteria |
| --- | --- | --- |
| **v0.1: Single-agent runtime** (preview on `main`) | Native CLI, offline mock, OpenAI streaming, one explicitly authorized read-only workspace tool, and local JSON sessions. See the [v0.1 design](design.md). | A native binary runs offline and persists a session. CI exercises permission boundaries and incremental streaming with a fixture. A real OpenAI smoke test is still unverified. |
| **v0.2: Session inspection, TUI, and tool execution** (next) | Start with `vaskor session show <id>`, then add a minimal TUI and a shared, deny-by-default tool interface. | A user can inspect a saved session offline. CLI and TUI use the same runtime and enforce the same tool policy. Tests verify denied requests have no workspace side effects. |
| **v0.3: Shared daemon and persistent sessions** | Add a local daemon and client protocol. The daemon, not the terminal, owns live sessions. | Two CLI clients reuse one daemon. Detaching a client leaves a run intact. Reopening a completed session does not re-run the model or its tools. |
| **v0.4: Multi-agent scheduling and workspace isolation** | Add a bounded scheduler and isolated workspaces for workers by default. Define dependency ordering and cancellation. | Two agents modifying the same path cannot overwrite each other's work or the main checkout. A scripted workload reproduces scheduling decisions without assuming deterministic model output. |
| **v0.5: Transactional integration and crash recovery** | Stage worker changes, validate checks and conflicts, and record durable integration checkpoints. Treat uncertain side effects as requiring explicit resolution. | A failed validation leaves the target unchanged. Crash-injection tests demonstrate that restart neither publishes partial changes nor silently repeats uncertain side effects. |
| **v1.0: Production readiness** | Stabilize the CLI, session format, and daemon protocol. Verify install and upgrade paths on macOS and Linux. Publish reproducible benchmarks against jcode. | Document compatibility and limits. Measure startup, memory, and parallel throughput under matched workloads and publish methodology and results, without assuming a performance win. |

## Next task

Add `vaskor session show <id>` as a small offline, read-only CLI command. It should open an existing session from private state, refuse invalid IDs, and never call a provider or run a tool. Session inspection is not session resume. Keep the CLI command usable before adding a TUI.
