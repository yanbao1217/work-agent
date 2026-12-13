"""Offline stand-in for a coding agent; both candidates implement the task."""

import os
from pathlib import Path


if int(os.environ["WA_ITERATION"]) == 1:
    code = """def lower_bound(values, target):
    for index, value in enumerate(values):
        if value >= target:
            return index
    return len(values)
"""
else:
    feedback = Path(os.environ["WA_FEEDBACK"]).read_text()
    if "comparison_budget" not in feedback:
        raise RuntimeError("The performance failure is missing from the feedback.")
    code = """def lower_bound(values, target):
    left, right = 0, len(values)
    while left < right:
        middle = (left + right) // 2
        if values[middle] < target:
            left = middle + 1
        else:
            right = middle
    return left
"""

Path("search.py").write_text(code)
