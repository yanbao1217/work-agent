import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "agent-loop"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


class AgentLoopTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(
            prefix="work-agent-test-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")
        )
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.repo = root / "输入 repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "Base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.example = root / "验收 config"
        shutil.copytree(EXAMPLE, self.example)
        self.output = root / "运行 output"

    def invoke_cli(self):
        return subprocess.run(
            [sys.executable, "-m", "work_agent", "run", "--repo", str(self.repo),
             "--config", str(self.example / "config.json"), "--spec", str(self.example / "spec.md"),
             "--output", str(self.output)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )

    def run_loop(self, **changes):
        config_path = self.example / "config.json"
        config = json.loads(config_path.read_text())
        config.update(changes)
        config_path.write_text(json.dumps(config))
        proc = self.invoke_cli()
        report_path = self.output / "report.json"
        self.assertTrue(report_path.is_file(), proc.stderr)
        return proc.returncode, json.loads(report_path.read_text())

    def test_feedback_repair_on_distinct_measured_commits(self):
        code, report = self.run_loop()
        self.assertEqual((code, report["status"]), (0, "passed"), report)
        first, last = report["iterations"]
        self.assertEqual([first["status"], last["status"]], ["failed", "passed"])
        self.assertNotEqual(first["candidate"], last["candidate"])
        self.assertEqual(report["candidate"], last["candidate"])
        self.assertIn("actual 1024", Path(first["feedback"]).read_text())
        self.assertRegex(Path(last["runner"]["stdout"]).read_text(), r"actual 10\b")
        for entry in (first, last):
            with self.subTest(candidate=entry["candidate"]):
                self.assertEqual(entry["candidate"], git(entry["checkout"], "rev-parse", "HEAD"))
                self.assertIn(entry["candidate"], Path(entry["runner"]["stdout"]).read_text())
                self.assertIn(entry["candidate"], Path(entry["review"]["stdout"]).read_text())
                self.assertIn("+def lower_bound", Path(entry["diff"]).read_text())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_exhausted_budget_preserves_failure(self):
        code, report = self.run_loop(max_iterations=1)
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "failed")
        only, = report["iterations"]
        self.assertIn("comparison_budget", Path(only["feedback"]).read_text())
        self.assertEqual(only["candidate"], report["candidate"])

    def test_review_can_veto_a_passing_runner(self):
        code, report = self.run_loop(
            runner_command=[sys.executable, "-c", "print('checks passed')"],
            review_command=[sys.executable, "-c", "raise SystemExit('review rejected')"],
            max_iterations=1,
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "failed")
        only, = report["iterations"]
        self.assertEqual(only["runner"]["exit_code"], 0)
        self.assertIn("review rejected", Path(only["feedback"]).read_text())

    def test_prepare_failure_stops_before_work(self):
        code, report = self.run_loop(test_command=[sys.executable, "-c", "raise SystemExit(3)"])
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "error")
        self.assertEqual(report["iterations"], [])
        self.assertIsNone(report["candidate"])

    def test_review_sees_pristine_candidate_after_runner_build(self):
        build = """
from pathlib import Path
Path('search.py').write_text('changed by build')
Path('build.tmp').touch()
"""
        check = """
import os, subprocess, sys
from pathlib import Path
candidate = Path(os.environ['WA_CANDIDATE'])
status = subprocess.check_output(['git', 'status', '--porcelain'], cwd=candidate)
if status or not (candidate / 'search.py').read_text().startswith('def lower_bound'):
    sys.exit('review inherited runner build outputs')
"""
        code, report = self.run_loop(
            runner_command=[sys.executable, "-c", build],
            review_command=[sys.executable, "-c", check],
            max_iterations=1,
        )
        self.assertEqual((code, report["status"]), (0, "passed"), report)

    def test_rewritten_spec_cannot_pass(self):
        original = (self.example / "spec.md").read_bytes()
        touch_spec = "import os, pathlib; pathlib.Path(os.environ['WA_SPEC']).write_text('changed')"
        code, report = self.run_loop(work_command=[sys.executable, "-c", touch_spec])
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "error")
        self.assertEqual((self.example / "spec.md").read_bytes(), original)

    def test_rewritten_benchmark_limit_cannot_pass(self):
        relax_and_run = """
import json, os, runpy
from pathlib import Path
suite = Path(os.environ['WA_ACCEPTANCE'])
path = suite / 'baseline.json'
baseline = json.loads(path.read_text())
baseline['max_reads'] = 1024
path.write_text(json.dumps(baseline))
runpy.run_path(str(suite / 'acceptance.py'), run_name='__main__')
"""
        code, report = self.run_loop(runner_command=[sys.executable, "-c", relax_and_run])
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "error")

    def test_runner_timeout_keeps_evidence_until_limit(self):
        code, report = self.run_loop(
            work_command=[sys.executable, "-c", "pass"],
            runner_command=[sys.executable, "-c",
                            "import time; print('probe started', flush=True); time.sleep(10)"],
            max_iterations=2, timeout_seconds=1,
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(report["status"], "failed", report)
        self.assertEqual(len(report["iterations"]), 2)
        for entry in report["iterations"]:
            with self.subTest(iteration=entry["iteration"]):
                self.assertEqual(entry["status"], "failed")
                self.assertTrue(entry["runner"]["timed_out"])
                self.assertNotEqual(entry["runner"]["exit_code"], 0)
                self.assertIn("probe started", Path(entry["runner"]["stdout"]).read_text())
                self.assertIn("timed out", Path(entry["feedback"]).read_text())

    def test_existing_output_is_preserved(self):
        self.output.mkdir()
        previous_report = self.output / "report.json"
        previous_report.write_text("prior run")
        self.assertNotEqual(self.invoke_cli().returncode, 0)
        self.assertEqual(previous_report.read_text(), "prior run")
        self.assertEqual(list(self.output.iterdir()), [previous_report])

    def test_output_in_input_repo_is_refused(self):
        self.output = self.repo / "run output"
        self.assertNotEqual(self.invoke_cli().returncode, 0)
        self.assertFalse(self.output.exists())
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
