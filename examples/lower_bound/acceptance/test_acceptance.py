"""Count indexed reads so results do not depend on machine speed."""

import os
import runpy
import subprocess
import unittest
from bisect import bisect_left
from itertools import combinations_with_replacement
from operator import index


class CountedSequence:
    def __init__(self, values):
        self.values = values
        self.reads = 0

    def __len__(self):
        return len(self.values)

    def __getitem__(self, index):
        if isinstance(index, slice):
            self.reads += len(range(*index.indices(len(self))))
        else:
            self.reads += 1
        return self.values[index]


def measure(search):
    values = CountedSequence(range(1024))
    position = check_position(search, values, 1023, 1023, "comparison_budget", "range(1024)")
    return position, values.reads


def check_position(search, values, target, expected, group, fixture=None):
    actual = search(values, target)
    try:
        position = index(actual)
    except TypeError:
        position = None
    if position != expected:
        raise AssertionError(
            f"{group}: lower_bound({fixture or values}, {target}): expected {expected}, actual {actual!r}"
        )
    return position


def check_contract(search):
    # Enumerate normalized inputs by length first so the first failure stays small.
    cases = 0
    translations = 0
    duplications = 0
    shift = 2 ** 65 + 7
    for length in range(6):
        for values in combinations_with_replacement((-2, 0, 2), length):
            shifted = tuple(value + shift for value in values)
            doubled = tuple(value for value in values for _ in range(2))
            for target in range(-3, 4):
                expected = sum(value < target for value in values)
                position = check_position(search, values, target, expected, "small-domain")
                cases += 1
                check_position(search, shifted, target + shift, position, "translation")
                translations += 1
                check_position(search, doubled, target, 2 * position, "duplication")
                duplications += 1
    return cases, translations, duplications


def check_boundaries(search):
    checks = 0
    # Endpoints span three steps of two, but interior gaps differ. Translate below int64 as well.
    negative_origin = -(2 ** 65 + 7)
    for origin in (0, negative_origin):
        values = tuple(origin + offset for offset in (0, 2, 3, 6))
        for target in range(origin - 1, origin + 8):
            expected = sum(value < target for value in values)
            check_position(search, values, target, expected, "uneven-spacing")
            checks += 1

    # Large-input fast paths can pass the four-element witness. Move every fourth key left by one
    # while preserving the first step and total span. Probe the resulting gaps at three ranks.
    warped = tuple(negative_origin + 2 * i - int(i % 4 == 2) for i in range(257))
    for i in (2, 126, 254):
        check_position(search, warped, warped[i] + 1, i + 1, "uneven-spacing", "warped(n=257)")
        checks += 1

    # First, middle and final equal runs around two power-of-two lengths.
    for length in (31, 32, 33, 1023, 1024, 1025):
        edge = length // 4
        values = (-17,) * edge + (-3,) * (length - 2 * edge) + (42,) * edge
        for target, expected in ((-18, 0), (-17, 0), (-16, edge), (-3, edge),
                                 (0, length - edge), (42, length - edge), (43, length)):
            check_position(search, values, target, expected, "repeated-boundary", f"plateaus(n={length})")
            checks += 1
    return checks


class LowerBound(unittest.TestCase):
    def test_position(self):
        search = runpy.run_path("search.py")["lower_bound"]
        cases, translations, duplications = check_contract(search)
        print(f"oracle cases={cases}, translation checks={translations}, duplication checks={duplications}")
        print(f"boundary checks={check_boundaries(search)}")

    def test_reads(self):
        search = runpy.run_path("search.py")["lower_bound"]
        expected, reference = measure(bisect_left)
        position, reads = measure(search)
        self.assertEqual(position, expected)
        print(f"comparison_budget: expected <= 11 reads, actual {reads}; bisect_left baseline {reference}")
        self.assertLessEqual(reads, 11, f"comparison_budget exceeded: {reads} indexed reads")

    def test_scope(self):
        # Compare the two pinned commits, including deletions and both sides of renames.
        diff = subprocess.check_output([
            "git", "diff", "--name-status", "--no-renames", "-z", "--ignore-submodules=none",
            os.environ["WA_BASE_SHA"], os.environ["WA_CANDIDATE_SHA"], "--",
        ])
        if diff not in (b"", b"A\0search.py\0", b"M\0search.py\0"):
            self.fail(f"scope: unexpected changes {diff[:200]!r}")
        print("scope: only search.py changed" if diff else "scope: unchanged")


if __name__ == "__main__":
    unittest.main()
