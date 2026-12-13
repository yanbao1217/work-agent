"""Exercise the public gate in local Git repositories, without simulated agents."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from textwrap import dedent


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "lower_bound"
GOOD = "from bisect import bisect_left as lower_bound\n"


class DeliveryGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(suffix=datetime.now().strftime("_%Y%m%d_%H%M%S"))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.base = self.commit("base")
        self.source = self.repo / "search.py"
        self.source.write_text(GOOD)
        self.sha = self.commit("candidate")
        self.task = self.root / "独立验收"
        shutil.copytree(EXAMPLE, self.task, ignore=shutil.ignore_patterns("__pycache__"))
        self.contract = self.task / "contract.json"
        self.suite = self.task / "acceptance" / "test_acceptance.py"
        self.doc = dict(json.loads(self.contract.read_text()), base=self.base)
        self.contract.write_text(json.dumps(self.doc, ensure_ascii=False))
        self.out = self.root / "evidence"

    def git(self, *args):
        return subprocess.check_output([
            "git", "-C", self.repo, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
            "-c", "commit.gpgSign=false", "-c", "core.hooksPath=" + os.devnull, *args
        ], text=True).strip()

    def commit(self, label):
        self.git("add", "--all")
        self.git("commit", "--allow-empty", "-qm", label)
        return self.git("rev-parse", "HEAD")

    def cli(self, *args, ok=True, env=None):
        process = subprocess.run([sys.executable, "-B", "-m", "work_agent", *args], cwd=ROOT,
                                 capture_output=True, text=True, timeout=15, env=env)
        details = process.stdout + process.stderr
        if not ok:
            self.assertNotEqual(process.returncode, 0, details)
            self.assertNotIn('"passed"', process.stdout)
            return process
        self.assertEqual(process.returncode, 0, details)
        return json.loads(process.stdout)

    def check(self, **kwargs):
        return self.cli("check", "--repo", self.repo, "--task", self.task, "--out", self.out, **kwargs)

    def verify(self, **kwargs):
        return self.cli("verify", "--out", self.out, **kwargs)

    def measure(self):
        result = self.check()
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["candidate"], self.sha)
        raw = (self.out / "report.json").read_bytes()
        self.assertEqual(result["report_sha256"], hashlib.sha256(raw).hexdigest())
        report = json.loads(raw)
        self.assertEqual(report["exit_code"], 0)
        self.assertIs(report["timed_out"], False)
        self.assertEqual(report["tests_passed"], 2)
        stdout = (self.out / "runner.stdout").read_text()
        self.assertIn("oracle cases=392, translation checks=392, duplication checks=392", stdout)
        self.assertIn("actual 10;", stdout)
        self.assertEqual(self.git("diff", "--name-only", self.base, self.sha), "search.py")
        self.assertEqual(self.git("status", "--porcelain"), "")
        return dict(candidate=self.sha, report_sha256=result["report_sha256"], verdict="pass",
                    evidence={"position": "392 cases and two transformations each, runner.stdout",
                              "reads": "10 indexed reads <= 11, runner.stdout",
                              "scope": "git diff --name-only returned search.py"})

    def review(self, data):
        (self.out / "review.json").write_text(json.dumps(data))

    def test_example_failure_then_fix_preserves_evidence(self):
        self.source.write_text("def lower_bound(a, x):\n    return next((i for i, v in enumerate(a) if v >= x), len(a))\n")
        first = self.commit("linear")
        self.check(ok=False)
        evidence = self.out / "report.json"
        original = evidence.read_bytes()
        self.assertEqual(json.loads(original)["candidate"], first)
        self.assertIn("actual 1024;", (self.out / "runner.stdout").read_text())
        self.review(dict(candidate=first, report_sha256=hashlib.sha256(original).hexdigest(),
                         verdict="pass", evidence=dict.fromkeys(("position", "reads", "scope"), "manual")))
        self.verify(ok=False)
        self.check(ok=False)
        self.source.write_text(GOOD)
        self.sha = self.commit("repair")
        self.out = self.root / "repaired"
        verdict = self.measure()
        self.verify(ok=False)
        self.review(verdict)
        self.assertEqual(self.verify()["status"], "passed")
        self.assertEqual(self.verify()["candidate"], self.sha)
        self.assertEqual(evidence.read_bytes(), original)

    def test_review_binds_one_measurement_and_all_terms(self):
        good = self.measure()
        for change in ({"candidate": self.base}, {"report_sha256": "0" * 64}, {"verdict": "ok"},
                       {"evidence": {"position": "tested", "reads": "10"}},
                       {"evidence": dict(good["evidence"], scope=" ")},
                       {"evidence": dict(good["evidence"], unknown="extra")}):
            with self.subTest(change=change):
                self.review(dict(good, **change))
                self.verify(ok=False)
        self.review(dict(good, verdict="fail"))
        self.verify(ok=False)
        self.assertTrue((self.out / "decision.json").is_file())
        self.review(good)
        self.verify(ok=False)
        (self.out / "decision.json").unlink()
        self.verify(ok=False)

    def test_review_cannot_be_reused_for_another_run_at_same_sha(self):
        first = self.measure()
        self.out = self.root / "second"
        second = self.measure()
        self.assertNotEqual(first["report_sha256"], second["report_sha256"])
        self.review(first)
        self.verify(ok=False)
        self.review(second)
        self.assertEqual(self.verify()["status"], "passed")

    def test_reverify_detects_drift_even_after_acceptance(self):
        self.review(self.measure())
        self.assertEqual(self.verify()["status"], "passed")
        files = ["candidate.diff", "runner.stdout", "runner.stderr", "completion.json",
                 "report.json", "contract.json", "acceptance/test_acceptance.py", "review.json", "decision.json"]
        for path in [self.contract, self.suite, self.source] + [self.out / name for name in files]:
            with self.subTest(path=path):
                original = path.read_bytes()
                try:
                    if path.name == "decision.json":
                        decision = json.loads(original)
                        self.assertEqual(decision["status"], "passed")
                        path.write_text(json.dumps(dict(decision, status="failed")))
                    else:
                        path.write_bytes(original + b" ")
                    self.verify(ok=False)
                finally:
                    path.write_bytes(original)
        self.assertEqual(self.verify()["status"], "passed")
        self.commit("new HEAD with identical tree")
        self.verify(ok=False)

    def test_invalid_contract_and_unrelated_revision(self):
        original = self.contract.read_text()
        self.git("checkout", "-q", "--orphan", "unrelated")
        foreign = self.commit("other history")
        self.git("checkout", "-q", "--detach", self.sha)
        for n, change in enumerate(({"goal": " "}, {"acceptance": {}}, {"base": self.base[:7]},
                                    {"base": foreign}, {"constraints": {"position": "duplicate"}},
                                    {"constraints": {"no": 1}}, {"work_command": ["unused"]},
                                    original.replace('"goal":', '"goal":"shadow","goal":'))):
            with self.subTest(change=change):
                self.out = self.root / str(n)
                self.contract.write_text(change if isinstance(change, str) else json.dumps(dict(self.doc, **change)))
                self.check(ok=False)

    def test_no_overwrite_no_candidate_control_of_tests(self):
        self.out = self.repo / "evidence"
        self.check(ok=False)
        self.assertFalse(self.out.exists())
        self.out = self.task / "inside"
        self.check(ok=False)
        self.assertFalse(self.out.exists())
        self.out = self.root / "outside"
        helper = self.task / "acceptance" / "helper"
        helper.symlink_to(self.source)
        self.check(ok=False)

    def test_failure_modes_leave_no_approved_candidate(self):
        cases = {
            "early": "import os\nos._exit(0)",
            "empty": "import unittest",
            "skipped": "import unittest\nclass Checks(unittest.TestCase):\n @unittest.skip('x')\n def test_it(self): pass",
            "xfail": "import unittest\nclass Checks(unittest.TestCase):\n @unittest.expectedFailure\n def test_it(self): self.fail()",
            "stop": """import unittest
class Checks(unittest.TestCase):
    def run(self, result):
        super().run(result)
        result.stop()
    def test_a(self): pass
    def test_b(self): self.fail()
""",
            "changed": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("search.py").write_text("different")
""",
            "patch": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("../candidate.diff").write_text("replaced")
""",
            "preapproved": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("../review.json").write_text("{}")
""",
            "timeout": "import time\ntime.sleep(15)",
        }
        for label, source in cases.items():
            with self.subTest(label=label):
                self.out = self.root / label
                self.suite.write_text(source + "\n")
                self.cli("check", "--repo", self.repo, "--task", self.task, "--out", self.out,
                         "--timeout", "1", ok=False)
                self.verify(ok=False)
                self.assertEqual(self.source.read_text(), GOOD)
        self.assertIs(json.loads((self.root / "timeout/report.json").read_text())["timed_out"], True)

    def test_isolation_and_log_redaction(self):
        self.suite.write_text(dedent("""
            import os, unittest, sys
            from pathlib import Path
            class Checks(unittest.TestCase):
                def test_it(self):
                    Path("generated.txt").touch()
                    print("observed: " + os.getenv("EXAMPLE_TOKEN", "not provided"))
                    print("warning", file=sys.stderr)
        """))
        secret = "synth-" + os.urandom(16).hex()
        output = self.check(env=dict(os.environ, EXAMPLE_TOKEN=secret))
        self.assertEqual(output["status"], "review")
        self.assertFalse((self.repo / "generated.txt").exists())
        self.assertIn("observed:", (self.out / "runner.stdout").read_text())
        self.assertIn("warning", (self.out / "runner.stderr").read_text())
        for path in self.out.iterdir():
            if path.is_file():
                self.assertNotIn(secret.encode(), path.read_bytes(), path.name)
