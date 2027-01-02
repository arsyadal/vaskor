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

    def invoke(self, *args, scenario=None, input_text=None):
        env = self.env.copy()
        if scenario:
            env.update(OPENAI_API_KEY=KEY, VASKOR_TEST_SCENARIO=scenario)
        return subprocess.run([BINARY, *args], cwd=self.cwd, env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=15, input=input_text)

    def session(self, process):
        records = list(self.home.glob(".vaskor/sessions/*/session.json"))
        self.assertEqual(len(records), 1, process.stderr)
        self.assertIn(f"session: {records[0]}", process.stderr)
        for private in [records[0], *tuple(records[0].parents)[:3]]:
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

    def assert_offline_tui_run(self, process, expected_listing):
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("[mock] Received: Hello", process.stdout)
        session = self.session(process)
        self.assertEqual(session["provider"], "mock")
        self.assertEqual(session["status"], "completed")
        self.assertEqual(session["prompt"], "Hello")
        self.assertEqual(session["tool_result"], expected_listing)
        self.assertFalse(self.requests.exists())

    def test_tui_runs_offline_when_listing_is_denied(self):
        process = self.invoke("tui", input_text="1\nHello\nn\nq\n")
        self.assert_offline_tui_run(process, None)

    def test_tui_runs_offline_when_listing_permission_is_blank(self):
        process = self.invoke("tui", input_text="1\nHello\n\nq\n")
        self.assert_offline_tui_run(process, None)

    def test_tui_recovers_from_invalid_choice_and_grants_listing(self):
        process = self.invoke("tui", input_text="invalid\n1\nHello\ny\nq\n")
        self.assert_offline_tui_run(process, {
            "names": ["nested", "visible.txt"], "truncated": False,
        })

    def test_tui_returns_to_menu_and_does_not_reuse_listing_permission(self):
        process = self.invoke("tui", input_text="1\nFirst\ny\n1\nSecond\nn\nq\n")
        self.assertEqual(process.returncode, 0, process.stderr)
        records = list(self.home.glob(".vaskor/sessions/*/session.json"))
        self.assertEqual(len(records), 2, process.stderr)
        sessions = [json.loads(record.read_bytes()) for record in records]
        self.assertEqual({session["prompt"]: session["tool_result"] is not None
                          for session in sessions}, {"First": True, "Second": False})
        self.assertFalse(self.requests.exists())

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

    def save_mock_session(self):
        process = self.invoke("run", "--allow-list", 'héllo\n"world"')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.session(process)
        record, = self.home.glob(".vaskor/sessions/*/session.json")
        return record

    def test_tui_inspects_saved_session_offline_without_modifying_it(self):
        record = self.save_mock_session()
        original = record.read_bytes()
        before = record.stat()
        process = self.invoke("tui", input_text=f"2\n{record.parent.name}\nq\n")
        self.assertEqual(process.returncode, 0, process.stderr)
        decoder = json.JSONDecoder()
        expected = json.loads(original)
        for offset, char in enumerate(process.stdout):
            if char == "{":
                try:
                    payload, _ = decoder.raw_decode(process.stdout, offset)
                except json.JSONDecodeError:
                    continue
                if payload == expected:
                    break
        else:
            self.fail(f"Saved session JSON missing from stdout: {process.stdout!r}")
        self.assertEqual(list(self.home.glob(".vaskor/sessions/*/session.json")), [record])
        self.assertEqual(record.read_bytes(), original)
        after = record.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertFalse(self.requests.exists())

    def test_tui_exits_cleanly_on_eof_or_quit_without_creating_state(self):
        for input_text in ("", "q\n1\nHello\ny\n", "1\nHello\n"):
            with self.subTest(input_text=input_text):
                process = self.invoke("tui", input_text=input_text)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertFalse((self.home / ".vaskor").exists())
                self.assertFalse(self.requests.exists())

    def test_tui_rejects_an_oversized_prompt_before_creating_state(self):
        process = self.invoke("tui", input_text="1\n" + "x" * 16385 + "\ny\nq\n")
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertIn("16384", process.stderr)
        self.assertFalse((self.home / ".vaskor").exists())

    def test_session_show_prints_saved_json_offline_without_modifying_it(self):
        record = self.save_mock_session()
        original = record.read_bytes()
        before = record.stat()
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        self.assertEqual(json.loads(process.stdout), json.loads(original))
        self.assertFalse(self.requests.exists())
        self.assertEqual(record.read_bytes(), original)
        after = record.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_session_show_rejects_invalid_id_without_writing_state(self):
        process = self.invoke("session", "show", "../outside")
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertFalse((self.home / ".vaskor").exists())

    def test_session_show_reports_missing_id_without_writing_state(self):
        process = self.invoke("session", "show", "01234567-89ab-4def-8123-456789abcdef")
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertTrue(process.stderr.strip(), "expected a missing-session diagnostic")
        self.assertFalse((self.home / ".vaskor").exists())

    def test_session_show_refuses_symlinked_record(self):
        record = self.save_mock_session()
        target = self.cwd / "outside.json"
        record.rename(target)
        record.symlink_to(target)
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertEqual(process.stdout, "")

    def test_session_show_refuses_malformed_json(self):
        record = self.save_mock_session()
        record.write_bytes(b'{"valid_prefix": true}\nnot JSON\n')
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertEqual(process.stdout, "")

    def test_session_show_escapes_terminal_controls_without_changing_values(self):
        record = self.save_mock_session()
        payload = json.loads(record.read_text(encoding="utf-8"))
        payload["response"] = "\x1b[31m\x7f\x9b\u202e"
        record.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertTrue(process.stdout.isascii())
        self.assertNotIn("\x1b", process.stdout)
        self.assertNotIn("\x7f", process.stdout)
        self.assertEqual(json.loads(process.stdout), payload)

    def test_session_show_refuses_mismatched_id(self):
        record = self.save_mock_session()
        payload = json.loads(record.read_text(encoding="utf-8"))
        payload["id"] = "01234567-89ab-4def-8123-456789abcdef"
        record.write_text(json.dumps(payload), encoding="utf-8")
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertEqual(process.stdout, "")

    def test_session_show_refuses_oversized_record(self):
        record = self.save_mock_session()
        with record.open("r+b") as file:
            file.truncate(16 * 1024 * 1024 + 1)
        process = self.invoke("session", "show", record.parent.name)
        self.assertEqual(process.returncode, 1, process.stderr)
        self.assertEqual(process.stdout, "")


if __name__ == "__main__":
    unittest.main()
