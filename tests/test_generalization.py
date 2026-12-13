"""Run the frozen example suite against a reference and identifiable faulty candidates."""

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from textwrap import dedent


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "agent-loop"


class GeneralizationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(
            prefix="generalization-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")
        )
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        cls.suite = cls.root / "acceptance"
        cls.suite.mkdir()
        subprocess.run(
            [sys.executable, "-I", "-B", str(EXAMPLE / "prepare.py")], check=True,
            cwd=cls.suite, env=dict(os.environ, WA_ACCEPTANCE=str(cls.suite)),
        )

    def run_candidate(self, source):
        source = dedent(source).strip() + "\n"
        candidate = self.root / self._testMethodName
        candidate.mkdir()
        (candidate / "search.py").write_text(source)
        return subprocess.run(
            [sys.executable, "-I", "-B", str(self.suite / "acceptance.py")],
            env=dict(os.environ, WA_CANDIDATE_SHA=hashlib.sha256(source.encode()).hexdigest()),
            cwd=candidate, capture_output=True, text=True, timeout=10,
        )

    def assert_rejected(self, source, witness):
        result = self.run_candidate(source)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(witness, result.stderr)

    def test_reference_passes(self):
        result = self.run_candidate("from bisect import bisect_left as lower_bound")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("oracle cases=392, translation checks=392, duplication checks=392", result.stdout)
        self.assertIn("actual 10; bisect_left baseline 10", result.stdout)

    def test_right_insertion_rejected(self):
        self.assert_rejected(
            "from bisect import bisect_right as lower_bound",
            "small-domain: lower_bound((-2,), -2): expected 0, actual 1",
        )

    def test_past_end_clamped_rejected(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                return min(bisect_left(values, target), max(0, len(values) - 1))
        """, "small-domain: lower_bound((-2,), -1): expected 1, actual 0")

    def test_arbitrary_duplicate_match_rejected(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                mid = len(values) // 2
                if values and values[mid] == target:
                    return mid
                return bisect_left(values, target)
        """, "duplication: lower_bound((-2, -2), -2): expected 0, actual 1")

    def test_narrowing_integer_rejected(self):
        self.assert_rejected("""
            from bisect import bisect_left
            from ctypes import c_int32
            def lower_bound(values, target):
                return bisect_left(values, c_int32(target).value)
        """, "translation: lower_bound((36893488147419103237,), 36893488147419103238): expected 1, actual 0")

    def test_non_index_result_rejected(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                return float(bisect_left(values, target))
        """, "small-domain: lower_bound((), -3): expected 0, actual 0.0")

    def test_linear_scan_exceeds_budget(self):
        result = self.run_candidate("""
            def lower_bound(values, target):
                return next((i for i, value in enumerate(values) if value >= target), len(values))
        """)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplication checks=392", result.stdout)
        self.assertIn("expected <= 11 reads, actual 1024", result.stdout)
        self.assertIn("comparison_budget exceeded", result.stderr)
