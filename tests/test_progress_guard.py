import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from progress_guard import assess, main, read_json, task_graph

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class ProgressGuardTests(unittest.TestCase):
    def setUp(self):
        self.plan = read_json(EXAMPLES / "plan.json")
        self.gate = read_json(EXAMPLES / "start-gate.json")
        self.progress = read_json(EXAMPLES / "zero-slack.json")

    def test_two_site_cases_in_both_formats(self):
        for name, status, code, finish, slack in [
            ("on-track", "on_track", 0, "04:40", 300),
            ("zero-slack", "zero_slack", 0, "04:45", 0),
            ("shortfall", "at_risk", 1, "04:50", -300),
        ]:
            with self.subTest(name=name):
                args = ["--plan", str(EXAMPLES / "plan.json"), "--start-gate", str(EXAMPLES / "start-gate.json"),
                        "--progress", str(EXAMPLES / f"{name}.json")]
                result = subprocess.run([sys.executable, str(ROOT / "progress_guard.py"), *args],
                                        capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, code, result.stderr)
                for fmt in ("markdown", "json"):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(main([*args, "--format", fmt]), code)
                    if fmt == "markdown":
                        self.assertEqual(result.stdout, out.getvalue())
                        self.assertIn(f"**{status.replace('_', ' ').upper()}**", result.stdout)
                        self.assertIn(f"Rollback slack in seconds: {slack}", result.stdout)
                    else:
                        report = json.loads(out.getvalue())
                        self.assertEqual(report["status"], status)
                        self.assertEqual(report["rollback_slack_seconds"], slack)
                        self.assertEqual(report["projected_finish"], f"2026-12-20T{finish}:00+00:00")
                        tasks = {row["id"]: row for row in report["timeline"]}
                        self.assertEqual(tasks["site-a-uplink"]["start"], tasks["site-b-uplink"]["start"])
                        joint = tasks["joint-validation"]
                        self.assertEqual(joint["depends_on"], ["site-a-uplink", "site-b-uplink"])
                        self.assertEqual(joint["start"], max(tasks[site]["finish"]
                                                             for site in joint["depends_on"]))
                        self.assertEqual(joint["finish_change_seconds"], -slack)

    def test_queued_tasks_cannot_start_in_the_past(self):
        self.progress["tasks"] = {}
        report = assess(self.plan, self.gate, self.progress)
        self.assertEqual(report["timeline"][0]["start"], report["observed_at"])
        self.assertEqual(report["rollback_slack_seconds"], -1200)

    def test_bad_plan_or_gate(self):
        for tasks in [
            [], {}, [self.plan["tasks"][0]] * 2,
            [{"id": 1, "depends_on": [], "minutes": 1}],
            [{"id": " ", "depends_on": [], "minutes": 1}],
            [{"id": "a", "depends_on": {}, "minutes": 1}],
            [{"id": "a", "depends_on": [1], "minutes": 1}],
            [{"id": "a", "depends_on": ["missing"], "minutes": 1}],
            [{"id": "a", "depends_on": [], "minutes": True}],
            [{"id": "a", "depends_on": [], "minutes": 0}],
        ]:
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                task_graph(tasks)
        first = self.gate["projected_timeline"][0]
        for changes in [
            {"status": "wait"}, {"blockers": [{"code": "x"}]}, {"projected_timeline": {}},
            {"projected_timeline": []}, {"projected_timeline": [first] * 4},
            {"projected_timeline": [{**first, "finish": first["start"]}, *self.gate["projected_timeline"][1:]]},
            {"rollback_deadline": "2026-12-20T04:44:00Z"},
            {"projected_finish": "2026-12-20T04:44:00Z"}, {"rollback_slack_seconds": False},
            {"rollback_slack_seconds": 1},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assess(self.plan, {**self.gate, **changes}, self.progress)
        with self.assertRaises(ValueError):
            assess({**self.plan, "window_start": "2026-12-20T04:01:00Z"}, self.gate, self.progress)
        with self.assertRaises(ValueError):
            assess({**self.plan, "window_end": "2026-12-20T05:05:00Z"}, {
                **self.gate, "rollback_deadline": "2026-12-20T04:40:00Z",
            }, self.progress)

    def test_rejects_invalid_progress_and_dependencies(self):
        for changes in [
            {"at": None}, {"at": "2026-12-19T23:20:00"},
            {"at": "2026-12-19T23:20:00.1-05:00"}, {"at": "2026-12-19T22:59:59-05:00"},
            {"tasks": []}, {"tasks": {"unknown": {}}},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assess(self.plan, self.gate, {**self.progress, **changes})
        for updates in [
            {"prechecks": {"status": "pending"}},
            {"prechecks": {"status": "completed", "started_at": "2026-12-19T22:59:59-05:00",
                           "finished_at": "2026-12-19T23:05:00-05:00"}},
            {"prechecks": {"status": "completed", "started_at": "2026-12-19T23:00:00-05:00",
                           "finished_at": "2026-12-19T23:21:00-05:00"}},
            {"site-b-uplink": {"status": "running", "started_at": "2026-12-19T23:05:00-05:00",
                               "expected_finish": "2026-12-19T23:19:00-05:00"}},
            {"site-b-uplink": {"status": "running", "started_at": "2026-12-19T23:04:59-05:00",
                               "expected_finish": "2026-12-19T23:30:00-05:00"}},
            {"joint-validation": {"status": "running", "started_at": "2026-12-19T23:19:00-05:00",
                                  "expected_finish": "2026-12-19T23:34:00-05:00"}},
        ]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                assess(self.plan, self.gate,
                       {**self.progress, "tasks": {**self.progress["tasks"], **updates}})

    def test_invalid_cli_writes_no_decision(self):
        cyclic = copy.deepcopy(self.plan)
        cyclic["tasks"][0]["depends_on"] = ["joint-validation"]
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / "test.json"
            args = ["--plan", str(plan), "--start-gate", str(EXAMPLES / "start-gate.json"),
                    "--progress", str(EXAMPLES / "zero-slack.json")]
            for data, message in [(json.dumps(cyclic), "cycle"), ('{"a":1,"a":2}', "duplicate JSON key")]:
                plan.write_text(data)
                with contextlib.redirect_stderr(io.StringIO()) as error, contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main(args), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(message, error.getvalue())
