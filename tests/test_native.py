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

    def status(self, expected=0):
        command = [sys.executable, "-B", "-m", "work_agent", "native", "status", "--output", str(self.output)]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        if expected:
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        return json.loads(result.stdout)

    def test_progress_status_events_and_bounded_feedback(self):
        self.prepare(iterations=1, suite="""
            import sys, unittest
            class LargeOutput(unittest.TestCase):
                def test_budget(self):
                    print("private_noise" * 10000, file=sys.stderr)
                    self.fail("comparison_budget: comparison count above threshold")
        """)
        self.assertEqual(self.status()["next"], "measure")
        self.implement("value")
        measured = self.stage("measure")
        progress = self.status()
        self.assertEqual(progress, json.loads((self.output / "progress.json").read_text()))
        self.assertEqual((progress["phase"], progress["next"], progress["iteration"]), ("review", "decide", 1))
        self.assertEqual(progress["candidate"], measured["candidate"])
        self.assertNotEqual(progress["runner_exit_code"], 0)
        final = self.decide(measured["candidate"], expected=1)
        before = {p: p.read_bytes() for p in self.output.glob("*.json")}
        log = self.output / "native.log"
        log_bytes = log.read_bytes()
        progress = self.status()
        self.assertIsNone(progress["next"])
        self.assertEqual(progress["status"], final["status"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.output.glob("*.json")})
        self.assertEqual(log_bytes, log.read_bytes())
        events = [json.loads(line) for line in log_bytes.splitlines()]
        self.assertEqual([e["stage"] for e in events], ["init", "freeze", "measure", "decide"])
        self.assertTrue(all(e["duration_ms"] >= 0 and e["timestamp"] and e["status"] for e in events))
        self.assertEqual(events[-2]["runner_exit_code"], progress["runner_exit_code"])
        self.assertEqual(events[-1]["outcome"], "failed")
        self.assertTrue((self.output / events[-2]["evidence"]).exists())
        desc = (self.output / progress["feedback"]).read_text()
        self.assertIn("comparison_budget", desc)
        self.assertNotIn("private_noise", desc)
        self.assertIn("private_noise", (self.output / progress["stderr"]).read_text())
        self.assertLess(len(desc), 2000)

    def test_report_cannot_upgrade_failed_results_or_erase_round_evidence(self):
        self.prepare()
        self.implement("value")
        measured = self.stage("measure")
        entry = measured["iterations"][0]
        files = [Path(entry["directory"]) / name for name in
                 ("report.json", "results.json", "runner.stderr", "candidate.diff")]
        original = {f: f.read_bytes() for f in files}
        entry["runner"]["exit_code"] = 0
        (self.output / "report.json").write_text(json.dumps(measured))
        self.status(expected=2)
        # Even if both report copies agree, neither can replace the runner's results.json.
        files[0].write_text(json.dumps(entry))
        self.assertIn("runner result", self.status(expected=2))
        files[0].write_bytes(original[files[0]])
        final = self.decide(measured["candidate"], expected=2)
        self.assertEqual(final["status"], "error")
        self.assertEqual(original, {f: f.read_bytes() for f in files})
        self.assertFalse((files[0].parent / "review.json").exists())
        self.assertTrue(json.loads((self.output / "native.log").read_text().splitlines()[-1])["error"])

    def test_completed_run_detects_evidence_drift_and_malformed_manifest(self):
        self.prepare()
        self.implement("abs(value)")
        measured = self.stage("measure")
        final = self.decide(measured["candidate"])
        self.implement("value")
        self.status(expected=2)
        self.implement("abs(value)")
        self.assertEqual(self.status()["status"], "passed")
        entry = final["iterations"][0]
        folder = Path(entry["directory"])
        for name in ("runner.stderr", "runner.stdout", "candidate.diff", "results.json", "review.json", "feedback.txt"):
            with self.subTest(name=name):
                path = folder / name
                original = path.read_bytes()
                path.write_bytes(original + b"bad")
                self.status(expected=2)
                path.write_bytes(original)
        entry["evidence_sha256"] = {}
        for path, record in ((self.output / "report.json", final), (folder / "report.json", entry)):
            path.write_text(json.dumps(record))
        self.status(expected=2)

    def test_interrupted_artifacts_block_status_and_dispatch(self):
        self.prepare()
        lock = self.output / ".stage-lock"
        lock.touch()
        self.assertIn("interrupted", self.status(expected=2))
        self.stage("measure", expected=2)
        self.assertTrue(lock.exists())
        lock.unlink()
        orphan = self.output / "iteration-001"
        orphan.mkdir()
        self.assertIn("incomplete", self.status(expected=2))
        self.stage("measure", expected=2)
        self.assertEqual(list(orphan.iterdir()), [])

    def test_work_head_drift_blocks_review_and_allows_commits_during_repair(self):
        self.prepare()
        self.implement("value")
        first = self.stage("measure")
        rejected = self.decide(first["candidate"], "fail")
        self.assertEqual(rejected["phase"], "work")
        work = self.output / "work"
        self.implement("abs(value)")
        command = ["git", "-C", str(work), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                   "-c", "commit.gpgSign=false", "commit", "-q", "-am", "Fix"]
        subprocess.run(command, check=True)
        self.assertEqual(self.status()["next"], "measure")
        second = self.stage("measure")
        subprocess.run(["git", "-C", str(work), "checkout", "--detach", first["candidate"]], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.status(expected=2)
        self.assertEqual(self.decide(second["candidate"], expected=2)["status"], "error")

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
