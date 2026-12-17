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
