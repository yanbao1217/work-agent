"""Count indexed reads so results do not depend on machine speed."""

import runpy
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
    position = search(values, 1023)
    return position, values.reads


def check_position(search, values, target, expected, group):
    actual = search(values, target)
    try:
        position = index(actual)
    except TypeError:
        position = None
    if position != expected:
        raise AssertionError(
            f"{group}: lower_bound({values}, {target}): expected {expected}, actual {actual!r}"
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


class LowerBound(unittest.TestCase):
    def test_position(self):
        search = runpy.run_path("search.py")["lower_bound"]
        cases, translations, duplications = check_contract(search)
        print(f"oracle cases={cases}, translation checks={translations}, duplication checks={duplications}")

    def test_reads(self):
        search = runpy.run_path("search.py")["lower_bound"]
        expected, reference = measure(bisect_left)
        position, reads = measure(search)
        self.assertEqual(position, expected)
        print(f"comparison_budget: expected <= 11 reads, actual {reads}; bisect_left baseline {reference}")
        self.assertLessEqual(reads, 11, f"comparison_budget exceeded: {reads} indexed reads")


if __name__ == "__main__":
    unittest.main()
