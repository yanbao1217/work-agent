"""Run the frozen example suite against a reference and identifiable faulty candidates."""

import subprocess
import sys
import unittest
from pathlib import Path
from textwrap import dedent


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from work_agent.storage import temporary

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "lower_bound" / "acceptance" / "test_acceptance.py"


class GeneralizationTest(unittest.TestCase):
    def run_candidate(self, source):
        with temporary("generalization-") as temp:
            candidate = Path(temp)
            (candidate / "search.py").write_text(dedent(source).strip() + "\n")
            return subprocess.run(
                # Git scope is exercised on real commits in test_gate.py.
                [sys.executable, "-I", "-B", str(EXAMPLE), "LowerBound.test_position", "LowerBound.test_reads"],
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
        self.assertIn("boundary checks=63", result.stdout)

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

    def test_hybrid_search_cannot_return_an_interior_equal_element(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                lo, hi = 0, len(values)
                while hi - lo > 12:
                    mid = (lo + hi) // 2
                    item = values[mid]
                    if item == target:
                        return mid
                    if item < target:
                        lo = mid + 1
                    else:
                        hi = mid
                return bisect_left(values, target, lo, hi)
        """, "repeated-boundary: lower_bound(plateaus(n=31), -3): expected 7, actual 15")

    def test_endpoints_cannot_establish_uniform_spacing(self):
        source = """
            from bisect import bisect_left
            def lower_bound(values, target):
                n = len(values)
                if n >= {cutoff}:
                    start = values[0]
                    step = values[1] - start
                    if step > 0 and values[-1] - start == (n - 1) * step:
                        return min(n, max(0, (target - start + step - 1) // step))
                return bisect_left(values, target)
        """
        for cutoff, witness in (
            (3, "uneven-spacing: lower_bound((0, 2, 3, 6), 4): expected 3, actual 2"),
            (32, "uneven-spacing: lower_bound(warped(n=257), -36893488147419103235): expected 3, actual 2"),
        ):
            with self.subTest(cutoff=cutoff):
                self.assert_rejected(source.format(cutoff=cutoff), witness)

    def test_targets_below_int64_are_not_clamped(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                return bisect_left(values, max(target, -(2 ** 63)))
        """, "-36893488147419103240): expected 0, actual 4")

    def test_search_range_is_not_limited_to_budget_fixture(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                return bisect_left(values, target, 0, min(1024, len(values)))
        """, "repeated-boundary: lower_bound(plateaus(n=1025), 43): expected 1025, actual 1024")

    def test_integral_float_on_measured_range_is_rejected(self):
        self.assert_rejected("""
            from bisect import bisect_left
            def lower_bound(values, target):
                n = len(values)
                if n >= 16 and values[0] == 0 and values[-1] == n - 1:
                    return min(n, max(0, target / 1))
                return bisect_left(values, target)
        """, "comparison_budget: lower_bound(range(1024), 1023): expected 1023, actual 1023.0")

    def test_index_protocol_without_numeric_equality_is_accepted(self):
        result = self.run_candidate("""
            from bisect import bisect_left
            class Position:
                def __init__(self, value): self.value = value
                def __index__(self): return self.value
            def lower_bound(values, target):
                return Position(bisect_left(values, target))
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("actual 10; bisect_left baseline 10", result.stdout)


if __name__ == "__main__":
    unittest.main()
