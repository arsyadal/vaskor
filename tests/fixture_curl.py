#!/usr/bin/env python3
"""Test-only curl stand-in. Refuses to contact the network."""
import json
import os
from pathlib import Path
import sys
import time

key = os.environ["OPENAI_API_KEY"]
assert all(key not in arg for arg in sys.argv), "credential was passed on argv"
assert sys.argv[-1] == "https://api.openai.com/v1/chat/completions"
assert sys.argv[1] in ("--disable", "-q")
request = json.load(sys.stdin)
assert request["stream"] is True
assert request["max_completion_tokens"] == 2048
with Path(os.environ["VASKOR_TEST_REQUESTS"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(request) + "\n")


def event(delta, finish=None):
    chunk = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    print("data: " + json.dumps(chunk), end="\n\n", flush=True)


scenario = os.environ["VASKOR_TEST_SCENARIO"]
if (scenario == "tool" and "tools" in request) or scenario in {"forged", "malformed"}:
    event({"tool_calls": [{"index": 0, "id": "call_fixture", "type": "function", "function": {
        "name": "list_workspace", "arguments": "{}" if scenario != "malformed" else '{"path":".."}'
    }}]})
    event({}, "tool_calls")
else:
    event({"content": "héllo "})
    if scenario == "incremental":
        marker = Path(os.environ["VASKOR_TEST_CONTINUE"])
        deadline = time.monotonic() + 8
        while not marker.exists():
            assert time.monotonic() < deadline, "parent did not receive the first chunk"
            time.sleep(0.01)
    event({"content": "world\x1b[31m"})
    event({}, "stop")
if scenario != "incomplete":
    print("data: [DONE]", end="\n\n", flush=True)
if "--write-out" in sys.argv:
    index = sys.argv.index("--write-out")
    assert sys.argv[index + 1] == "%{stderr}%{http_code}"
    print("502" if scenario == "bad_http_status" else "200", end="", file=sys.stderr)
