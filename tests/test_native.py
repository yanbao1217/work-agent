"""Exercise persisted handoffs between independent invocations of the native CLI."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from textwrap import dedent


ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE = """
    import json
    import unittest
    from pathlib import Path
    from magnitude import magnitude

    class Contract(unittest.TestCase):
        def test_fixture(self):
            pairs = json.loads(Path(__file__).with_name('cases.json').read_text())
            for value, expected in pairs:
                with self.subTest(value=value):
                    self.assertEqual(magnitude(value), expected)
"""


class NativeStagesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(
            prefix="native-handoff-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")
        )
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "input repo"
        self.repo.mkdir()
        git = ["git", "-C", str(self.repo)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "-c", "user.name=Native Test", "-c", "user.email=native@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "Base"],
                       check=True)
        self.output = self.root / "独立 验收"
        self.spec = self.root / "spec.md"
        self.spec.write_text("Return the magnitude of an integer.\n")

    def stage(self, name, *args, expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "work_agent", "native", name, "--output",
             str(self.output), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return json.loads((self.output / "report.json").read_text())

    def prepare(self, *, iterations=2, timeout=10, suite=ACCEPTANCE):
        initialized = self.stage("init", "--repo", self.repo, "--spec", self.spec,
                                 "--max-iterations", iterations, "--timeout-seconds", timeout)
        self.assertEqual(initialized["phase"], "prepare")
        folder = self.output / "acceptance"
        (folder / "test_acceptance.py").write_text(dedent(suite))
        (folder / "cases.json").write_text(json.dumps([[-3, 3], [0, 0], [5, 5]]))
        frozen = self.stage("freeze")
        self.assertEqual(frozen["phase"], "work")
        self.assertTrue(frozen["acceptance_sha256"])

    def implement(self, expr):
        (self.output / "work" / "magnitude.py").write_text(
            f"def magnitude(value):\n    return {expr}\n"
        )

    def decide(self, sha, verdict="pass", expected=0):
        reason = self.root / "reason.txt"
        reason.write_text("Inspected the candidate diff and fixture results.")
        return self.stage("decide", "--candidate", sha, "--verdict", verdict, "--reason-file", reason,
                          expected=expected)

    def test_failed_measurement_cannot_be_approved_then_repaired(self):
        self.prepare()
        self.implement("value")
        measured = self.stage("measure")
        first = measured["iterations"][0]
        self.assertEqual(measured["phase"], "review")
        self.assertNotEqual(first["runner"]["exit_code"], 0)
        self.assertIn("-3 != 3", Path(first["runner"]["stderr"]).read_text())
        rejected = self.decide(first["candidate"])
        self.assertEqual((rejected["phase"], rejected["status"]), ("work", "running"))
        first = rejected["iterations"][0]
        self.assertEqual(first["status"], "failed")
        self.assertIn("-3 != 3", Path(first["feedback"]).read_text())

        self.implement("abs(value)")
        second = self.stage("measure")
        sha = second["candidate"]
        self.assertNotEqual(sha, first["candidate"])
        entry = second["iterations"][-1]
        self.assertEqual(entry["runner"]["exit_code"], 0)
        stale = self.decide(first["candidate"], expected=2)
        self.assertEqual(stale, second)
        self.assertFalse((Path(entry["directory"]) / "review.json").exists())
        final = self.decide(sha)
        self.assertEqual((final["phase"], final["status"]), ("complete", "passed"))
        self.assertEqual(final["iterations"][-1]["review"]["candidate"], sha)
        self.assertFalse((self.repo / "magnitude.py").exists())

    def test_review_vetoes_green_runner_at_iteration_limit(self):
        self.prepare(iterations=1)
        self.implement("abs(value)")
        measured = self.stage("measure")
        self.assertEqual(measured["iterations"][0]["runner"]["exit_code"], 0)
        final = self.decide(measured["candidate"], verdict="fail", expected=1)
        self.assertEqual((final["phase"], final["status"]), ("complete", "failed"))
        self.assertIn("review (fail)", Path(final["iterations"][0]["feedback"]).read_text())
        self.assertEqual(self.stage("measure", expected=2), final)

    def test_changed_frozen_fixture_stops_measurement(self):
        self.prepare()
        (self.output / "acceptance" / "cases.json").write_text("[]")
        final = self.stage("measure", expected=2)
        self.assertEqual((final["phase"], final["status"]), ("complete", "error"))
        self.assertEqual(final["iterations"], [])

    def test_changed_runner_evidence_rejected_at_decision(self):
        self.prepare()
        self.implement("abs(value)")
        measured = self.stage("measure")
        entry = measured["iterations"][0]
        Path(entry["runner"]["stderr"]).write_text("replacement test log\n")
        final = self.decide(measured["candidate"], expected=2)
        self.assertEqual((final["phase"], final["status"]), ("complete", "error"))
        self.assertFalse((Path(entry["directory"]) / "review.json").exists())

    def test_timeout_is_measured_then_rejected_by_decision(self):
        self.prepare(iterations=1, timeout=1, suite="""
            import time, unittest
            class Slow(unittest.TestCase):
                def test_slow(self):
                    print("entered timed test", flush=True)
                    time.sleep(15)
        """)
        measured = self.stage("measure")
        entry = measured["iterations"][0]
        self.assertEqual(measured["phase"], "review")
        self.assertTrue(entry["runner"]["timed_out"])
        self.assertIn("entered timed test", Path(entry["runner"]["stdout"]).read_text())
        final = self.decide(measured["candidate"], expected=1)
        self.assertEqual(final["status"], "failed")
        self.assertIn("timed out", Path(final["iterations"][0]["feedback"]).read_text())
