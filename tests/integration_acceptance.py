"""Offline native CLI acceptance for v0.5 transactional integration and crash recovery."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BINARY = Path(sys.argv.pop(1)).resolve()
TIMEOUT = 15


class IntegrationAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vaskor-int-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        self.cwd = root / "workspace"
        self.cwd.mkdir()
        (self.cwd / "base.txt").write_text("base\n", encoding="utf-8")
        self.workloads = root / "workloads"
        self.workloads.mkdir()
        self.env = {**os.environ, "HOME": str(self.home)}
        self.env.pop("OPENAI_API_KEY", None)
        self.env.pop("VASKOR_CRASH_AFTER_PHASE", None)

    def invoke(self, *args, extra_env=None):
        env = {**self.env, **(extra_env or {})}
        return subprocess.run([BINARY, *args], cwd=self.cwd, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", timeout=TIMEOUT)

    def run_schedule(self, name, tasks):
        path = self.workloads / f"{name}.json"
        path.write_text(json.dumps({"schema_version": 1, "tasks": tasks}), encoding="utf-8")
        res = self.invoke("schedule", "run", "--max-workers", "2", str(path))
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)["id"]

    def test_stage_validate_and_commit_publishes_changes_and_refuses_replay(self):
        schedule_id = self.run_schedule("clean", [
            {"id": "a", "prompt": "write a", "write_path": "a.txt", "write_content": "alpha\n"},
            {"id": "b", "prompt": "write b", "write_path": "sub/b.txt", "write_content": "beta\n"},
        ])
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertFalse((self.cwd / "sub" / "b.txt").exists())

        res = self.invoke(
            "schedule", "integrate",
            "--check", "test -f a.txt && test -f sub/b.txt && test -f base.txt",
            schedule_id,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        cp = json.loads(res.stdout)
        self.assertEqual(cp["state"], "committed")
        self.assertEqual(len(cp["changes"]), 2)
        self.assertEqual((self.cwd / "a.txt").read_text(encoding="utf-8"), "alpha\n")
        self.assertEqual((self.cwd / "sub" / "b.txt").read_text(encoding="utf-8"), "beta\n")

        # Re-running integrate on a committed schedule must refuse to repeat side effects.
        replay = self.invoke("schedule", "integrate", schedule_id)
        self.assertEqual(replay.returncode, 1)
        self.assertIn("already integrated", replay.stderr)

    def test_failed_validation_leaves_target_unchanged(self):
        schedule_id = self.run_schedule("bad_check", [
            {"id": "a", "prompt": "write a", "write_path": "a.txt", "write_content": "bad\n"},
            {"id": "b", "prompt": "overwrite base", "write_path": "base.txt", "write_content": "modified\n"},
        ])
        res = self.invoke("schedule", "integrate", "--check", "false", schedule_id)
        self.assertEqual(res.returncode, 1)
        cp = json.loads(res.stdout)
        self.assertEqual(cp["state"], "failed")
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertEqual((self.cwd / "base.txt").read_text(encoding="utf-8"), "base\n")

    def test_conflicting_worker_outputs_fail_without_modifying_target(self):
        schedule_id = self.run_schedule("conflict", [
            {"id": "a", "prompt": "a", "write_path": "base.txt", "write_content": "from A\n"},
            {"id": "b", "prompt": "b", "write_path": "base.txt", "write_content": "from B\n"},
        ])
        res = self.invoke("schedule", "integrate", schedule_id)
        self.assertEqual(res.returncode, 1)
        cp = json.loads(res.stdout)
        self.assertEqual(cp["state"], "failed")
        self.assertIn("conflict", cp["error"])
        self.assertEqual((self.cwd / "base.txt").read_text(encoding="utf-8"), "base\n")

    def test_crash_injection_during_publish_marks_uncertain_and_blocks_silent_replay(self):
        schedule_id = self.run_schedule("crash_pub", [
            {"id": "a", "prompt": "a", "write_path": "out.txt", "write_content": "staged\n"},
        ])
        crashed = self.invoke(
            "schedule", "integrate", schedule_id,
            extra_env={"VASKOR_CRASH_AFTER_PHASE": "publishing"},
        )
        self.assertEqual(crashed.returncode, 99, crashed.stderr)
        # Crash before publish leaves target unchanged and checkpoint in 'publishing'.
        self.assertFalse((self.cwd / "out.txt").exists())
        st = self.invoke("schedule", "status", schedule_id)
        self.assertEqual(st.returncode, 0, st.stderr)
        self.assertEqual(json.loads(st.stdout)["state"], "publishing")

        # Restarting integrate must neither publish partial changes nor silently repeat;
        # it transitions the checkpoint to 'uncertain' and demands explicit resolution.
        restart = self.invoke("schedule", "integrate", schedule_id)
        self.assertEqual(restart.returncode, 1)
        self.assertEqual(json.loads(restart.stdout)["state"], "uncertain")
        self.assertFalse((self.cwd / "out.txt").exists())

        # Operator explicitly aborts -> target remains untouched and state becomes 'aborted'.
        aborted = self.invoke("schedule", "resolve", schedule_id, "--abort")
        self.assertEqual(aborted.returncode, 0, aborted.stderr)
        self.assertEqual(json.loads(aborted.stdout)["state"], "aborted")
        self.assertFalse((self.cwd / "out.txt").exists())

    def test_crash_after_staging_blocks_silent_replay_until_explicit_commit(self):
        schedule_id = self.run_schedule("crash_stage", [
            {"id": "a", "prompt": "a", "write_path": "ok.txt", "write_content": "hello\n"},
        ])
        crashed = self.invoke(
            "schedule", "integrate", schedule_id,
            extra_env={"VASKOR_CRASH_AFTER_PHASE": "staging"},
        )
        self.assertEqual(crashed.returncode, 99, crashed.stderr)
        self.assertFalse((self.cwd / "ok.txt").exists())

        # Re-running integrate refuses to silently replay.
        restart = self.invoke("schedule", "integrate", schedule_id)
        self.assertEqual(restart.returncode, 1)
        self.assertFalse((self.cwd / "ok.txt").exists())

        # Explicit operator resolution --commit publishes the staged change.
        committed = self.invoke("schedule", "resolve", schedule_id, "--commit")
        self.assertEqual(committed.returncode, 0, committed.stderr)
        self.assertEqual(json.loads(committed.stdout)["state"], "resolved_committed")
        self.assertEqual((self.cwd / "ok.txt").read_text(encoding="utf-8"), "hello\n")


if __name__ == "__main__":
    unittest.main()
