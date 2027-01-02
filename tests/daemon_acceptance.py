"""Offline native CLI acceptance: python3 tests/daemon_acceptance.py ./vaskor"""
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

BINARY = Path(sys.argv.pop(1)).resolve()
TIMEOUT = 10


class DaemonAcceptance(unittest.TestCase):
    def setUp(self):
        # Darwin and Linux both impose short AF_UNIX path limits.
        temp = tempfile.TemporaryDirectory(prefix="vaskor-d-", dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.state = self.home / ".vaskor"
        self.endpoint = self.state / "daemon.sock"
        self.env = {**os.environ, "HOME": str(self.home)}
        self.env.pop("OPENAI_API_KEY", None)

    def invoke(self, *args):
        return subprocess.run([BINARY, *args], cwd=self.home, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", timeout=TIMEOUT)

    def successful_cli(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def start_server(self, extra_env=None):
        env = {**self.env, **(extra_env or {})}
        server = subprocess.Popen([BINARY, "daemon", "serve"], cwd=self.home,
                                  env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8")
        self.addCleanup(self.reap, server)
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            if server.poll() is not None:
                stdout, stderr = server.communicate()
                self.fail(f"daemon exited before readiness: {server.returncode}, {stdout!r}, {stderr!r}")
            try:
                with self.connect() as peer:
                    peer.sendall(b'{"version":1,"op":"ping"}\n')
                    self.assert_success(self.read_reply(peer))
                    return server
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.02)
        self.fail(f"daemon did not start listening at {self.endpoint}")

    @staticmethod
    def reap(server):
        if server.poll() is None:
            server.kill()
        server.communicate(timeout=TIMEOUT)

    def stop_server(self, server):
        self.successful_cli("daemon", "stop")
        _, stderr = server.communicate(timeout=TIMEOUT)
        self.assertEqual(server.returncode, 0, stderr)
        self.assertFalse(self.endpoint.exists(), "socket survived graceful shutdown")

    def connect(self):
        peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        peer.settimeout(TIMEOUT)
        try:
            peer.connect(str(self.endpoint))
        except OSError:
            peer.close()
            raise
        return peer

    def read_frame(self, wire):
        line = wire.readline(131072)
        self.assertTrue(line.endswith(b"\n"), f"missing newline in frame: {line!r}")
        return json.loads(line)

    def read_reply(self, peer):
        with peer.makefile("rb") as wire:
            result = self.read_frame(wire)
        self.assertEqual(set(result), {"version", "ok", "id", "error"})
        self.assertIs(type(result["version"]), int)
        self.assertEqual(result["version"], 1)
        return result

    def assert_event_shape(self, event):
        self.assertEqual(set(event), {"version", "seq", "event", "text", "status", "error"})
        self.assertEqual(event["version"], 1)
        self.assertIs(type(event["seq"]), int)
        self.assertGreater(event["seq"], 0)
        return event

    def subscribe_all(self, session_id, after=None):
        req = {"version": 1, "op": "subscribe", "id": session_id}
        if after is not None:
            req["after"] = after
        with self.connect() as peer:
            peer.sendall(json.dumps(req).encode("utf-8") + b"\n")
            with peer.makefile("rb") as wire:
                reply = self.read_frame(wire)
                self.assertEqual(set(reply), {"version", "ok", "id", "error"})
                if not reply["ok"]:
                    return reply, []
                events = []
                while True:
                    ev = self.assert_event_shape(self.read_frame(wire))
                    events.append(ev)
                    if ev["event"] == "done":
                        break
                self.assertEqual(wire.read(1), b"")
                return reply, events

    def request(self, **request):
        with self.connect() as peer:
            peer.sendall(json.dumps(request).encode("utf-8") + b"\n")
            return self.read_reply(peer)

    def assert_uuid(self, value):
        self.assertIsInstance(value, str)
        self.assertEqual(str(uuid.UUID(value)), value)
        return value

    def assert_success(self, reply):
        self.assertIs(reply["ok"], True, reply)
        self.assertEqual(reply["error"], "")
        return self.assert_uuid(reply["id"])

    def cli_ping(self):
        return self.assert_uuid(self.successful_cli("daemon", "ping").removesuffix("\n"))

    def assert_completed(self, session_id, prompt):
        session = json.loads(self.successful_cli("session", "show", session_id))
        self.assertEqual(session["status"], "completed", session)
        self.assertEqual(session["provider"], "mock")
        self.assertEqual(session["prompt"], prompt)
        self.assertEqual(session["response"], f"[mock] Received: {prompt}\n")

    def session_records(self):
        return sorted((self.state / "sessions").glob("*/session.json"))

    def test_cli_lifecycle_private_socket_and_second_server(self):
        server = self.start_server()
        self.assertIsNone(server.poll(), "serve must stay in the foreground")
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        original = self.endpoint.lstat()
        self.assertTrue(stat.S_ISSOCK(original.st_mode))
        self.assertEqual(stat.S_IMODE(original.st_mode), 0o600)
        daemon_id = self.cli_ping()
        self.assertEqual(self.cli_ping(), daemon_id)
        self.assertEqual(self.assert_success(self.request(version=1, op="ping")), daemon_id)

        second = self.invoke("daemon", "serve")
        self.assertNotEqual(second.returncode, 0, second.stdout)
        current = self.endpoint.lstat()
        self.assertEqual((current.st_dev, current.st_ino), (original.st_dev, original.st_ino))
        self.assertIsNone(server.poll())
        self.assertEqual(self.cli_ping(), daemon_id)

        cli_id = self.assert_uuid(self.successful_cli("daemon", "submit", "hi").removesuffix("\n"))
        raw_id = self.assert_success(self.request(version=1, op="submit", prompt="raw hello"))
        self.assertNotEqual(cli_id, raw_id)
        self.assertEqual(self.cli_ping(), daemon_id)  # Serial request loop drains both jobs.
        self.stop_server(server)
        self.assert_completed(cli_id, "hi")
        self.assert_completed(raw_id, "raw hello")

        replacement = self.start_server()
        self.assertNotEqual(self.cli_ping(), daemon_id)
        self.stop_server(replacement)

    def test_invalid_requests_do_not_create_sessions(self):
        server = self.start_server()
        daemon_id = self.cli_ping()
        cases = (
            b'{not json}\n',
            b'{"version":2,"op":"submit","prompt":"must not run"}\n',
            b'{"version":1,"op":"submit","prompt":""}\n',
            b'{"version":1,"op":"submit"}\n',
        )
        for request in cases:
            with self.subTest(request=request):
                with self.connect() as peer:
                    peer.sendall(request)
                    reply = self.read_reply(peer)
                self.assertIs(reply["ok"], False, reply)
                self.assertEqual(reply["id"], "")
                self.assertIsInstance(reply["error"], str)
                self.assertTrue(reply["error"])
                self.assertEqual(self.cli_ping(), daemon_id)
                self.assertEqual(self.session_records(), [])
        self.stop_server(server)

    def test_submit_survives_peer_disconnect_without_reply(self):
        server = self.start_server()
        self.assertEqual(self.session_records(), [])
        with self.connect() as peer:
            # Disable receiving before sending, so even a fast server cannot
            # deliver an acknowledgement to this client.
            peer.shutdown(socket.SHUT_RD)
            peer.sendall(b'{"version":1,"op":"submit","prompt":"disconnected"}\n')
        self.cli_ping()
        self.stop_server(server)
        records = self.session_records()
        self.assertEqual(len(records), 1, records)
        self.assert_completed(self.assert_uuid(records[0].parent.name), "disconnected")

    def test_live_subscribe_detach_mid_stream_and_reconnect_with_cursor(self):
        server = self.start_server({"VASKOR_DAEMON_CHUNK_DELAY_MS": "60"})
        daemon_id = self.cli_ping()
        session_id = self.assert_uuid(
            self.successful_cli("daemon", "submit", "stream me").removesuffix("\n")
        )

        # Attach while the run is actively streaming, read only the first chunk, then disconnect.
        with self.connect() as peer:
            peer.sendall(json.dumps({"version": 1, "op": "subscribe", "id": session_id}).encode("utf-8") + b"\n")
            with peer.makefile("rb") as wire:
                reply = self.read_frame(wire)
                self.assertEqual(self.assert_success(reply), session_id)
                first = self.assert_event_shape(self.read_frame(wire))
        self.assertEqual(first["event"], "chunk")
        self.assertEqual(first["seq"], 1)
        self.assertEqual(first["text"], "[mock] ")

        # Daemon remains responsive to other clients while the run is still active.
        self.assertEqual(self.cli_ping(), daemon_id)

        # Reconnect with cursor after=1 via CLI attach; should receive only remaining chunks.
        rest_output = self.successful_cli("daemon", "attach", "--after", "1", session_id)
        self.assertEqual(rest_output, "Received: stream me\n")
        self.assertEqual(first["text"] + rest_output, "[mock] Received: stream me\n")

        # Reconnect after completion with after=1 via raw protocol; no replay or new session.
        reply, events = self.subscribe_all(session_id, after=1)
        self.assertEqual(self.assert_success(reply), session_id)
        self.assertEqual([e["seq"] for e in events], [2, 3, 4, 5])
        self.assertEqual("".join(e["text"] for e in events if e["event"] == "chunk"), "Received: stream me\n")
        self.assertEqual(events[-1]["event"], "done")
        self.assertEqual(events[-1]["status"], "completed")

        # Reconnect with after >= final seq still yields a clean terminal done event without chunks.
        reply_end, events_end = self.subscribe_all(session_id, after=5)
        self.assertEqual(self.assert_success(reply_end), session_id)
        self.assertEqual(len(events_end), 1)
        self.assertEqual(events_end[0]["event"], "done")
        self.assertEqual(events_end[0]["status"], "completed")

        self.stop_server(server)
        self.assertEqual(len(self.session_records()), 1)
        self.assert_completed(session_id, "stream me")

    def test_attach_completed_session_across_daemon_restart_without_replay(self):
        server = self.start_server()
        session_id = self.assert_uuid(
            self.successful_cli("daemon", "submit", "persisted \x1b[31mred").removesuffix("\n")
        )
        first_attach = self.successful_cli("daemon", "attach", session_id)
        self.assertEqual(first_attach, "[mock] Received: persisted \ufffd[31mred\n")
        self.stop_server(server)

        record_path = self.state / "sessions" / session_id / "session.json"
        before_bytes = record_path.read_bytes()
        before_stat = record_path.stat()

        # Start a fresh daemon instance; attaching reads persisted output without re-running.
        restarted = self.start_server()
        second_attach = self.successful_cli("daemon", "attach", session_id)
        self.assertEqual(second_attach, "[mock] Received: persisted \ufffd[31mred\n")
        reply, events = self.subscribe_all(session_id)
        self.assertEqual(self.assert_success(reply), session_id)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event"], "chunk")
        self.assertEqual(events[0]["text"], "[mock] Received: persisted \x1b[31mred\n")
        self.assertEqual(events[1]["event"], "done")
        self.assertEqual(events[1]["status"], "completed")
        self.stop_server(restarted)

        self.assertEqual(len(self.session_records()), 1)
        self.assertEqual(record_path.read_bytes(), before_bytes)
        self.assertEqual(record_path.stat().st_mtime_ns, before_stat.st_mtime_ns)

    def test_subscribe_refuses_unknown_invalid_and_orphaned_in_progress_sessions(self):
        server = self.start_server()

        # Invalid CLI attach arguments.
        bad_id = self.invoke("daemon", "attach", "not-a-uuid")
        self.assertEqual(bad_id.returncode, 2)
        bad_after = self.invoke("daemon", "attach", "--after", "nope", str(uuid.uuid4()))
        self.assertEqual(bad_after.returncode, 2)

        # Unknown session UUID.
        missing_id = str(uuid.uuid4())
        missing = self.invoke("daemon", "attach", missing_id)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("not found", missing.stderr)

        # Orphaned in_progress session on disk must never be auto-replayed.
        orphan_id = str(uuid.uuid4())
        sessions_dir = self.state / "sessions"
        sessions_dir.mkdir(mode=0o700, exist_ok=True)
        orphan_dir = sessions_dir / orphan_id
        orphan_dir.mkdir(mode=0o700)
        orphan_path = orphan_dir / "session.json"
        orphan_record = {
            "schema_version": 1,
            "id": orphan_id,
            "status": "in_progress",
            "provider": "mock",
            "model": "",
            "prompt": "interrupted",
            "response": "",
            "tool_result": None,
            "error": None,
        }
        orphan_path.write_text(json.dumps(orphan_record) + "\n", encoding="utf-8")
        os.chmod(orphan_path, 0o600)

        reply, events = self.subscribe_all(orphan_id)
        self.assertIs(reply["ok"], False, reply)
        self.assertEqual(events, [])
        self.assertIn("not active", reply["error"])
        self.assertEqual(json.loads(orphan_path.read_text(encoding="utf-8"))["status"], "in_progress")

        self.stop_server(server)


if __name__ == "__main__":
    unittest.main()
