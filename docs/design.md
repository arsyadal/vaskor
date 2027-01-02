# Vaskor v0.1 design

Vaskor is a native coding agent harness written in Blood. `vaskor` is its first interface. The first milestone proves one bounded agent run before introducing a daemon, workers, or repository writes.

For later milestones and their exit criteria, see the [roadmap](roadmap.md). The experimental v0.3 work has a separate [daemon protocol](daemon.md).

## Vertical slice

1. `vaskor run <prompt>` starts one run in the current directory. `--provider mock` is the default and runs offline. `--provider openai` explicitly selects the live provider.
2. Save an `in_progress` session with the prompt before contacting a provider. Stream the response to stdout. Keep session paths and diagnostics on stderr.
3. With `--allow-list`, a provider may request `list_workspace` once. The runtime validates the tool name and empty JSON arguments, lists only non-hidden names at the workspace root, and feeds the bounded result back for a final model turn. Without that flag, no tool may execute. No shell, file reads, file writes, or model-selected paths are exposed as tools.
4. Store the response and any tool result in a versioned local JSON record. Mark finished runs `completed` or `failed`. An interrupted run may remain `in_progress`; this version never replays it automatically.

## Boundaries

- Model output and workspace data are untrusted. Escape terminal control characters in streamed output. Tool authorization lives in the runtime, not in the provider prompt.
- Live mode can send the prompt and, if separately authorized, visible workspace names to OpenAI. The mock never makes a network request. The API credential stays in the process environment, not session records or process arguments.
- Session records contain prompts, model responses, and possibly workspace names. Keep them outside the workspace in a private state directory. Saving is local, not synced by Vaskor.
- The prompt is capped at 16 KiB, the tool returns at most 64 names, and a run makes at most two model requests. Each OpenAI request asks for at most 2,048 completion tokens and times out after 300 seconds. This version is not a sandbox, crash recovery system, or durable task scheduler.

## Acceptance

A native build runs without credentials using the mock, streams a response, completes a session and shows where it was stored. The same run with `--allow-list` exercises one read-only tool call, then completes. Tests cover denied, unknown and malformed tool requests, output escaping, and provider stream decoding. Live transport is tested without requiring a real API key wherever possible.
