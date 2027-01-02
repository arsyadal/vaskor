"""Offline native CLI acceptance for v0.4 bounded scheduler and workspace isolation."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

BINARY = Path(sys.argv.pop(1)).resolve()
TIMEOUT = 15


class ScheduleAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vaskor-sched-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        self.cwd = root / "workspace"
        self.cwd.mkdir()
        (self.cwd / "shared.txt").write_text("original main checkout\n", encoding="utf-8")
        (self.cwd / ".hidden").write_text("secret\n", encoding="utf-8")
        self.workloads = root / "workloads"
        self.workloads.mkdir()
        self.env = {**os.environ, "HOME": str(self.home)}
        self.env.pop("OPENAI_API_KEY", None)

    def write_workload(self, name, data):
        path = self.workloads / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def invoke(self, *args):
        return subprocess.run([BINARY, *args], cwd=self.cwd, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", timeout=TIMEOUT)

    def test_parallel_workers_modifying_same_path_stay_isolated(self):
        workload = self.write_workload("same_path", {
            "schema_version": 1,
            "tasks": [
                {
                    "id": "agent-a",
                    "prompt": "edit shared for A",
                    "write_path": "shared.txt",
                    "write_content": "written by agent A\n",
                    "delay_ms": 40,
                },
                {
                    "id": "agent-b",
                    "prompt": "edit shared for B",
                    "write_path": "shared.txt",
                    "write_content": "written by agent B\n",
                    "delay_ms": 40,
                },
            ],
        })
        result = self.invoke("schedule", "run", "--max-workers", "2", str(workload))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["max_workers"], 2)
        self.assertGreaterEqual(report["max_observed_concurrency"], 1)
        self.assertLessEqual(report["max_observed_concurrency"], 2)

        # Main checkout must remain completely untouched.
        self.assertEqual((self.cwd / "shared.txt").read_text(encoding="utf-8"), "original main checkout\n")

        by_id = {t["id"]: t for t in report["tasks"]}
        ws_a = Path(by_id["agent-a"]["workspace"])
        ws_b = Path(by_id["agent-b"]["workspace"])
        self.assertNotEqual(ws_a, ws_b)
        self.assertEqual((ws_a / "shared.txt").read_text(encoding="utf-8"), "written by agent A\n")
        self.assertEqual((ws_b / "shared.txt").read_text(encoding="utf-8"), "written by agent B\n")
        # Hidden files from main checkout are never snapshotted into worker workspaces.
        self.assertFalse((ws_a / ".hidden").exists())
        self.assertFalse((ws_b / ".hidden").exists())
        self.assertEqual(stat.S_IMODE(ws_a.stat().st_mode) & 0o077, 0)
        self.assertEqual(stat.S_IMODE(ws_b.stat().st_mode) & 0o077, 0)

    def test_dependency_ordering_and_bounded_concurrency_are_reproducible(self):
        workload = self.write_workload("dag", {
            "schema_version": 1,
            "tasks": [
                {"id": "plan", "prompt": "step 1", "delay_ms": 20},
                {"id": "build-a", "prompt": "step 2a", "depends_on": ["plan"], "delay_ms": 40},
                {"id": "build-b", "prompt": "step 2b", "depends_on": ["plan"], "delay_ms": 40},
                {"id": "build-c", "prompt": "step 2c", "depends_on": ["plan"], "delay_ms": 40},
                {"id": "verify", "prompt": "step 3", "depends_on": ["build-a", "build-b", "build-c"]},
            ],
        })
        result = self.invoke("schedule", "run", "--max-workers", "2", str(workload))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["max_workers"], 2)
        self.assertEqual(report["max_observed_concurrency"], 2)

        events = report["events"]
        started_seq = {e["task_id"]: e["seq"] for e in events if e["kind"] == "started"}
        completed_seq = {e["task_id"]: e["seq"] for e in events if e["kind"] == "completed"}
        for branch in ("build-a", "build-b", "build-c"):
            self.assertLess(completed_seq["plan"], started_seq[branch])
            self.assertLess(completed_seq[branch], started_seq["verify"])
        for ev in events:
            self.assertLessEqual(ev["active_workers"], 2)

    def test_cancellation_propagates_to_dependents_without_blocking_independent_tasks(self):
        workload = self.write_workload("cancel", {
            "schema_version": 1,
            "tasks": [
                {"id": "root-cancel", "prompt": "cancelled", "cancel": True},
                {"id": "child", "prompt": "depends on cancelled", "depends_on": ["root-cancel"]},
                {"id": "grandchild", "prompt": "transitive", "depends_on": ["child"]},
                {"id": "independent", "prompt": "still runs", "write_path": "ok.txt", "write_content": "ok\n"},
            ],
        })
        result = self.invoke("schedule", "run", "--max-workers", "2", str(workload))
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "incomplete")
        by_id = {t["id"]: t for t in report["tasks"]}
        self.assertEqual(by_id["root-cancel"]["status"], "cancelled")
        self.assertEqual(by_id["child"]["status"], "cancelled")
        self.assertEqual(by_id["grandchild"]["status"], "cancelled")
        self.assertEqual(by_id["independent"]["status"], "completed")
        self.assertEqual((Path(by_id["independent"]["workspace"]) / "ok.txt").read_text(encoding="utf-8"), "ok\n")
        self.assertFalse((self.cwd / "ok.txt").exists())

        started_ids = {e["task_id"] for e in report["events"] if e["kind"] == "started"}
        self.assertEqual(started_ids, {"independent"})

    def test_invalid_workloads_and_unsafe_paths_are_refused(self):
        cases = [
            ("cycle", {"schema_version": 1, "tasks": [
                {"id": "a", "prompt": "a", "depends_on": ["b"]},
                {"id": "b", "prompt": "b", "depends_on": ["a"]},
            ]}),
            ("unknown_dep", {"schema_version": 1, "tasks": [
                {"id": "a", "prompt": "a", "depends_on": ["missing"]},
            ]}),
            ("escape_path", {"schema_version": 1, "tasks": [
                {"id": "a", "prompt": "a", "write_path": "../escape.txt", "write_content": "no"},
            ]}),
            ("hidden_path", {"schema_version": 1, "tasks": [
                {"id": "a", "prompt": "a", "write_path": ".git/config", "write_content": "no"},
            ]}),
        ]
        for name, data in cases:
            with self.subTest(case=name):
                path = self.write_workload(name, data)
                res = self.invoke("schedule", "run", str(path))
                self.assertEqual(res.returncode, 2, res.stderr)
        bad_workers = self.invoke("schedule", "run", "--max-workers", "0", str(self.workloads / "cycle.json"))
        self.assertEqual(bad_workers.returncode, 2)


if __name__ == "__main__":
    unittest.main()
