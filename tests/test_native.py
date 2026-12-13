"""Exercise persisted handoffs between independent invocations of the native CLI."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch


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
        if "--brief" in args:
            if expected == 2:
                self.assertFalse(result.stdout.strip(), "invalid evidence must not produce a handoff")
                return None
            return json.loads(result.stdout)
        if name != "status" and expected != 2:
            self.assertEqual(Path(result.stdout.strip()), (self.output / "report.json").resolve())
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

    def test_brief_handoff_from_current_stage_and_verified_recovery(self):
        initial = self.stage("init", "--repo", self.repo, "--spec", self.spec, "--brief")
        base = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(initial, {"phase": "prepare", "base": base})
        suite = self.output / "acceptance"
        (suite / "test_acceptance.py").write_text(dedent(ACCEPTANCE))
        (suite / "cases.json").write_text("[[-3, 3]]")
        self.assertEqual(self.stage("freeze", "--brief"), {"phase": "work", "base": base})
        reason = self.root / "reason.txt"
        reason.write_text("Compared pinned tests and review checkout.")
        for index, expr in enumerate(("value", "abs(value)"), 1):
            self.implement(expr)
            measured = self.stage("measure", "--brief")
            folder = self.output / measured["round"]
            raw = json.loads((folder / "results.json").read_text())
            facts = {"round": f"iteration-{index:03d}", "candidate": raw["candidate"]}
            self.assertEqual(measured, dict(facts, phase="review", runner_exit_code=2 - index, timed_out=False))
            progress = self.output / "progress.json"
            progress.write_text('{"phase":"complete","status":"passed"}')
            self.assertEqual(self.stage("status", "--brief"), measured)
            self.assertEqual(json.loads(progress.read_text())["phase"], "complete")
            decision = self.stage("decide", "--candidate", raw["candidate"], "--verdict", "pass",
                                  "--reason-file", reason, "--brief")
            if index == 1:
                self.assertEqual(decision, dict(facts, phase="work"))
                self.assertTrue((folder / "feedback.txt").is_file())
            else:
                self.assertEqual(decision, dict(facts, phase="complete", status="passed"))
                self.assertEqual(self.stage("status", "--brief"), decision)
                (folder / "runner.stderr").write_text("changed evidence")
                self.stage("status", "--brief", expected=2)

    def test_retry_delta_reconstructs_tree_and_binds_source(self):
        self.prepare()
        work = self.output / "work"
        git = ["git", "-C", str(work)]
        (work / "stable").write_text("stable content\n" * 300)
        (work / "old.bin").write_bytes(bytes(range(256)))
        (work / "remove").write_text("remove this")
        self.implement("value")
        initial = self.stage("measure", "--brief")
        previous = initial["candidate"]
        self.assertNotIn("delta_from", initial)
        self.assertFalse((self.output / initial["round"] / "delta.diff").exists())
        self.decide(previous, "fail")

        (work / "old.bin").rename(work / "renamed.bin")
        (work / "remove").unlink()
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "-qm", "Intermediate change"], check=True)
        self.implement("abs(value)")
        (work / "added.bin").write_bytes(b"new\x00binary")
        measured = self.stage("measure", "--brief")
        folder = self.output / measured["round"]
        delta = folder / "delta.diff"
        self.assertEqual(measured["delta_from"], previous)
        self.assertEqual(self.stage("status", "--brief"), measured)
        self.assertLess(delta.stat().st_size, (folder / "candidate.diff").stat().st_size)
        env = dict(os.environ, GIT_INDEX_FILE=str(self.root / "patch-index"))
        subprocess.run([*git, "read-tree", previous], env=env, check=True)
        subprocess.run([*git, "apply", "--cached", "--binary", str(delta)], env=env, check=True)
        self.assertEqual(subprocess.check_output([*git, "write-tree"], env=env),
                         subprocess.check_output([*git, "rev-parse", measured["candidate"] + "^{tree}"]))

        original = delta.read_bytes()
        delta.unlink()
        self.stage("status", "--brief", expected=2)
        delta.write_bytes(original)
        top, local = self.output / "report.json", folder / "report.json"
        saved = {p: p.read_bytes() for p in (top, local)}
        for source in ("0" * len(previous), None):
            report = json.loads(saved[top])
            entry = report["iterations"][-1]
            if source:
                entry["delta_from"] = source
            else:
                del entry["delta_from"]
            top.write_text(json.dumps(report))
            local.write_text(json.dumps(entry))
            self.stage("status", "--brief", expected=2)
        for path, raw in saved.items():
            path.write_bytes(raw)
        self.assertEqual(self.stage("status", "--brief"), measured)
        delta.write_bytes(original + b"changed")
        self.assertEqual(self.decide(measured["candidate"], expected=2)["status"], "error")
        self.assertFalse((folder / "review.json").exists())

    def test_no_delta_for_empty_fork_or_larger_patch(self):
        for scenario in ("empty", "fork", "larger"):
            with self.subTest(scenario=scenario):
                self.output = self.root / scenario
                self.prepare()
                self.implement("abs(value)")
                work = self.output / "work"
                large = work / "large"
                large.write_text("large fixture\n" * 100)
                first = self.stage("measure")
                self.decide(first["candidate"], "fail")
                if scenario == "fork":
                    subprocess.run(["git", "-C", str(work), "checkout", "--quiet", "--detach", first["base"]], check=True)
                    self.implement("value")
                elif scenario == "larger":
                    large.unlink()
                second = self.stage("measure", "--brief")
                self.assertNotIn("delta_from", second)
                self.assertFalse((self.output / second["round"] / "delta.diff").exists())
                self.assertEqual(self.stage("status", "--brief"), second)

    def test_test_process_cannot_replace_git_patch_before_review(self):
        for number, filename in ((1, "candidate.diff"), (2, "delta.diff")):
            with self.subTest(filename=filename):
                self.output = self.root / filename
                self.prepare(suite=f"""
                    import os, unittest
                    from pathlib import Path
                    class Runner(unittest.TestCase):
                        def test_write(self):
                            if os.environ['WA_ITERATION'] == '{number}':
                                (Path.cwd().parent / '{filename}').write_text("unrelated patch")
                """)
                self.implement("value")
                if number == 2:
                    (self.output / "work" / "stable").write_text("stable fixture\n" * 100)
                    first = self.stage("measure", "--brief")
                    self.decide(first["candidate"], "fail")
                    self.implement("abs(value)")
                report = self.stage("measure", expected=2)
                self.assertEqual(report["status"], "error")
                self.assertIn("patch changed", report["error"])
                self.decide(report["candidate"], expected=2)
                self.assertFalse((self.output / f"iteration-{number:03d}" / "review.json").exists())

    def test_review_file_validates_before_decision_and_preserves_complete_reason(self):
        self.prepare(iterations=2)
        self.implement("value")
        previous = self.stage("measure")["candidate"]
        first = self.output / "iteration-001" / "decision.json"
        first.write_text(json.dumps(dict(candidate=previous, verdict="pass", reason="reviewed the code")))
        self.assertEqual(self.stage("decide", "--review-file", first, "--brief")["phase"], "work")
        self.implement("abs(value)")
        measured = self.stage("measure")
        sha = measured["candidate"]
        folder = self.output / "iteration-002"
        path = folder / "decision.json"
        good = dict(candidate=sha, verdict="pass", reason="independently checked")
        before = {p: p.read_bytes() for p in (self.output / "report.json", self.output / "progress.json",
                                              folder / "report.json", folder / "results.json")}
        for invalid in ([], {}, dict(good, candidate=previous), dict(good, verdict=True),
                        dict(good, reason=None), dict(good, reason=" \n"), dict(good, extra="ignored")):
            with self.subTest(invalid=invalid):
                path.write_text(json.dumps(invalid))
                self.stage("decide", "--review-file", path, expected=2)
        path.write_text('{"verdict":"fail",' + json.dumps(good)[1:])
        self.stage("decide", "--review-file", path, expected=2)
        path.write_text("[")
        self.stage("decide", "--review-file", path, expected=2)
        for bad in (dict(good, verdict="fail"), dict(good, candidate=previous)):
            path.write_text(json.dumps(bad))
            self.stage("decide", "--candidate", sha, "--verdict", "pass", "--reason-file", path, expected=2)
        path.write_text(json.dumps(good))
        for extra in (("--verdict", "fail"), ("--reason-file", path), ("--candidate", sha)):
            self.stage("decide", "--review-file", path, *extra, expected=2)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertFalse((folder / "review.json").exists())
        self.assertFalse((folder / "feedback.txt").exists())

        secret = "test-review-credential"
        reason = f"Review {sha}. {secret}. Comparison threshold needs a fix. " + "x" * 700
        path.write_text(json.dumps(dict(good, verdict="fail", reason=reason)))
        with patch.dict(os.environ, {"EXAMPLE_TOKEN": secret}):
            final = self.stage("decide", "--review-file", path, "--brief", expected=1)
        self.assertEqual(final["status"], "failed")  # A green runner cannot override a review veto.
        self.assertEqual(json.loads((folder / "review.json").read_text())["reason"], reason.replace(secret, "[REDACTED]"))
        feedback = (folder / "feedback.txt").read_text()
        self.assertEqual(feedback.count(sha), 1)
        self.assertNotIn(secret, feedback)
        self.assertIn("threshold needs a fix", feedback)
        self.assertIn("review.json", feedback)
        self.assertEqual(self.status()["status"], "failed")

    def test_completion_receipt_distinguishes_verbose_progress_from_test_diagnostics(self):
        for diagnostics in (False, True):
            with self.subTest(diagnostics=diagnostics):
                self.output = self.root / str(diagnostics)
                self.prepare(suite=f"""
                    import os, unittest
                    class Contract(unittest.TestCase):
                        def test_stdout(self):
                            print("application output")
                        def test_stderr(self):
                            if {diagnostics}:
                                os.write(2, b'test_extra (tests.Contract) ... ok\\n')
                """)
                entry = self.stage("measure")["iterations"][0]
                result = entry["runner"]
                self.assertEqual(result["tests_passed"], 2)
                self.assertIs(result["stderr_is_progress"], not diagnostics)
                self.assertIn("application output", Path(result["stdout"]).read_text())
                stderr = Path(result["stderr"]).read_bytes()
                self.assertEqual(b"test_extra" in stderr, diagnostics)
                receipt_file = Path(entry["directory"]) / "completion.json"
                original = receipt_file.read_bytes()
                receipt = json.loads(original)
                self.assertEqual((receipt["candidate"], receipt["planned"], receipt["passed"]), (entry["candidate"], 2, 2))
                self.assertEqual(receipt["progress_sha256"] == hashlib.sha256(stderr).hexdigest(), not diagnostics)
                for key, invalid in (("candidate", "0" * 40), ("planned", 3), ("passed", True), ("progress_sha256", "0" * 64)):
                    receipt_file.write_text(json.dumps(dict(receipt, **{key: invalid})))
                    self.stage("status", "--brief", expected=2)
                receipt_file.write_bytes(original)
                self.assertEqual(self.status()["phase"], "review")
                if diagnostics:
                    receipt_file.unlink()
                    self.assertEqual(self.decide(entry["candidate"], expected=2)["status"], "error")
                else:
                    self.assertEqual(self.decide(entry["candidate"])["status"], "passed")
                    receipt_file.unlink()
                    self.stage("status", "--brief", expected=2)

    def test_premature_zero_exit_cannot_be_reviewed_as_success(self):
        self.prepare()
        (self.output / "work" / "magnitude.py").write_text("import os\nos._exit(0)\n")
        report = self.stage("measure", expected=2)
        self.assertEqual((report["phase"], report["status"]), ("complete", "error"))
        self.assertIn("completion receipt", report["error"])
        folder = self.output / "iteration-001"
        raw = json.loads((folder / "results.json").read_text())
        self.assertEqual(raw["exit_code"], 0)
        self.assertNotIn("tests_passed", raw)
        self.assertFalse((folder / "completion.json").exists())
        self.decide(report["candidate"], expected=2)
        self.assertFalse((folder / "review.json").exists())

    def test_incomplete_or_skipped_suite_keeps_failure_repairable(self):
        for suite in ("""
            import unittest
            class Partial(unittest.TestSuite):
                def countTestCases(self):
                    return 2
            def load_tests(loader, tests, pattern):
                return Partial([unittest.FunctionTestCase(lambda: None)])
        """, """
            import unittest
            class Skipped(unittest.TestCase):
                @unittest.skip("unavailable")
                def test_skipped(self): pass
        """):
            self.output = self.root / ("partial" if "Partial" in suite else "skip")
            self.prepare(suite=suite)
            report = self.stage("measure")
            result = report["iterations"][0]["runner"]
            self.assertNotEqual(result["exit_code"], 0)
            self.assertNotIn("tests_passed", result)
            self.assertFalse((self.output / "iteration-001" / "completion.json").exists())
            self.assertEqual(self.decide(report["candidate"])["phase"], "work")

    def test_frozen_legacy_runner_keeps_its_original_evidence_contract(self):
        self.prepare()
        report_path = self.output / "report.json"
        report = json.loads(report_path.read_text())
        checked = ROOT / "work_agent" / report.pop("runner_script")
        report_path.write_text(json.dumps(report))
        self.stage("status", "--brief", expected=2)  # A new runner cannot downgrade by dropping its marker.
        hashes = report["runner_files_sha256"]
        del hashes[str(checked)]
        legacy = checked.with_name("acceptance.py")
        hashes[str(legacy)] = hashlib.sha256(legacy.read_bytes()).hexdigest()
        report_path.write_text(json.dumps(report))
        self.implement("abs(value)")
        measured = self.stage("measure")
        result = measured["iterations"][0]["runner"]
        self.assertEqual(result["argv"][-1], str(legacy))
        self.assertNotIn("tests_passed", result)
        self.assertNotIn("stderr_is_progress", result)
        self.assertEqual(self.decide(measured["candidate"])["status"], "passed")
        self.assertEqual(self.status()["status"], "passed")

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
        fixture = self.output / "acceptance" / "cases.json"
        original = fixture.read_bytes()
        fixture.write_text("[]")
        final = self.stage("measure", expected=2)
        self.assertEqual((final["phase"], final["status"]), ("complete", "error"))
        self.assertEqual(final["iterations"], [])
        fixture.write_bytes(original)
        self.assertEqual(self.stage("status", "--brief"), {"phase": "complete", "status": "error"})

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
        self.assertIs(self.stage("status", "--brief")["timed_out"], True)
        self.assertIn("entered timed test", Path(entry["runner"]["stdout"]).read_text())
        final = self.decide(measured["candidate"], expected=1)
        self.assertEqual(final["status"], "failed")
        self.assertEqual(self.stage("status", "--brief")["status"], "failed")
        self.assertIn("timed out", Path(final["iterations"][0]["feedback"]).read_text())
