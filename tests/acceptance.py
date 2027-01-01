"""End-to-end tests for the native executable, without network or credentials."""
import json
import os
from pathlib import Path
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

BINARY = Path(sys.argv.pop(1)).resolve()
FIXTURE = Path(__file__).with_name("fixture_curl.py")
KEY = "fixture_value_not_a_real_token"


class Acceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vaskor-test-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "home"
        self.home.mkdir()
        self.cwd = root / "workspace"
        self.cwd.mkdir()
        (self.cwd / "visible.txt").write_text("must never be read", encoding="utf-8")
        (self.cwd / ".hidden").touch()
        (self.cwd / "nested").mkdir()
        (self.cwd / "nested" / "child.txt").touch()
        self.requests = root / "requests.jsonl"
        bin_dir = root / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        shutil.copyfile(FIXTURE, curl)
        curl.chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home), "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "VASKOR_TEST_REQUESTS": str(self.requests)}
        self.env.pop("OPENAI_API_KEY", None)

    def invoke(self, *args, scenario=None):
        env = self.env.copy()
        if scenario:
            env.update(OPENAI_API_KEY=KEY, VASKOR_TEST_SCENARIO=scenario)
        return subprocess.run([BINARY, *args], cwd=self.cwd, env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=15)

    def session(self, process):
        records = list(self.home.glob(".vaskor/sessions/*/session.json"))
        self.assertEqual(len(records), 1, process.stderr)
        self.assertIn(f"session: {records[0]}", process.stderr)
        for private in [records[0], *records[0].parents[:3]]:
            self.assertEqual(stat.S_IMODE(private.stat().st_mode) & 0o077, 0)
        raw = records[0].read_text(encoding="utf-8")
        self.assertNotIn(KEY, raw)
        return json.loads(raw)

    def live(self, *args, scenario=None):
        return self.invoke("run", "--provider", "openai", "--model", "test-model", *args,
                           "hello", scenario=scenario)

    def test_mock_does_not_contact_provider(self):
        process = self.invoke("run", "hi")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout, "[mock] Received: hi\n")
        session = self.session(process)
        self.assertEqual(session["status"], "completed")
        self.assertIsNone(session["tool_result"])
        self.assertFalse(self.requests.exists())

    def test_mock_lists_visible_entries_only(self):
        process = self.invoke("run", "--allow-list", "hi")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(self.session(process)["tool_result"], {
            "names": ["nested", "visible.txt"], "truncated": False,
        })

    def test_mock_listing_is_bounded(self):
        for i in range(70):
            (self.cwd / f"file-{i:02}").touch()
        process = self.invoke("run", "--allow-list", "hi")
        self.assertEqual(process.returncode, 0, process.stderr)
        result = self.session(process)["tool_result"]
        self.assertEqual(len(result["names"]), 64)
        self.assertTrue(result["truncated"])

    def test_live_output_arrives_before_done(self):
        marker = self.home / "continue"
        env = {**self.env, "OPENAI_API_KEY": KEY, "VASKOR_TEST_SCENARIO": "incremental",
               "VASKOR_TEST_CONTINUE": str(marker)}
        cmd = [BINARY, "run", "--provider", "openai", "--model", "test-model", "hello"]
        with subprocess.Popen(cmd, cwd=self.cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                expected = "héllo ".encode()
                first = b""
                while len(first) < len(expected):
                    ready, _, _ = select.select([process.stdout], [], [], 4)
                    self.assertTrue(ready, "stdout did not stream before the fixture finished")
                    part = os.read(process.stdout.fileno(), len(expected) - len(first))
                    self.assertTrue(part, "provider closed before streaming the first chunk")
                    first += part
                self.assertEqual(first, expected)
                self.assertIsNone(process.poll())
                marker.touch()
                remaining, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, stderr.decode())
                self.assertEqual(remaining.decode(), "world�[31m\n")
            finally:
                marker.touch()
                if process.poll() is None:
                    process.kill()

    def test_live_tool_round_and_terminal_sanitization(self):
        process = self.live("--allow-list", scenario="tool")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout, "héllo world�[31m\n")
        session = self.session(process)
        self.assertEqual(session["status"], "completed")
        first, second = map(json.loads, self.requests.read_text().splitlines())
        self.assertEqual(first["messages"], [{"role": "user", "content": "hello"}])
        self.assertEqual(first["tools"][0]["function"]["name"], "list_workspace")
        self.assertNotIn("tools", second)
        assistant, tool = second["messages"][1:]
        call = assistant["tool_calls"][0]
        self.assertEqual(call["type"], "function")
        self.assertEqual(call["id"], tool["tool_call_id"])
        self.assertEqual(json.loads(tool["content"]), session["tool_result"])

    def test_unapproved_tool_is_never_executed(self):
        process = self.live(scenario="forged")
        self.assertEqual(process.returncode, 1, process.stderr)
        session = self.session(process)
        self.assertEqual(session["status"], "failed")
        self.assertIsNone(session["tool_result"])
        sent, = map(json.loads, self.requests.read_text().splitlines())
        self.assertNotIn("tools", sent)

    def test_malformed_tool_arguments_are_never_executed(self):
        process = self.live("--allow-list", scenario="malformed")
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIsNone(self.session(process)["tool_result"])
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_incomplete_live_response_is_not_success(self):
        process = self.live(scenario="incomplete")
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIn("IncompleteStream", process.stderr)
        self.assertEqual(self.session(process)["status"], "failed")

    def test_non_200_status_is_not_success_even_with_valid_sse(self):
        process = self.live(scenario="bad_http_status")
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIn("TransportFailed", process.stderr)
        self.assertEqual(self.session(process)["status"], "failed")

    def test_missing_key_fails_without_starting_transport(self):
        process = self.live()
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIn("OPENAI_API_KEY", process.stderr)
        self.assertEqual(self.session(process)["status"], "failed")
        self.assertFalse(self.requests.exists())

    def test_key_with_header_whitespace_is_not_forwarded(self):
        self.env["OPENAI_API_KEY"] = "value\nAnother-Header: value"
        process = self.live()
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIn("printable non-space", process.stderr)
        self.assertFalse(self.requests.exists())

    def test_refuses_symlinked_session_root(self):
        (self.home / ".vaskor").symlink_to(self.cwd, target_is_directory=True)
        process = self.invoke("run", "hi")
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertIn("private directory", process.stderr)
        self.assertFalse((self.cwd / "sessions").exists())

    def test_rejects_invalid_invocation_without_writing_state(self):
        process = self.invoke("run", "--unknown", "hello")
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertFalse((self.home / ".vaskor").exists())


if __name__ == "__main__":
    unittest.main()
