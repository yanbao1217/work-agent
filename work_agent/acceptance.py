"""Run a frozen unittest module against the candidate checkout in the current directory."""

import importlib.util
import os
from pathlib import Path
import sys
import unittest


def run_tests():
    path = Path(os.environ["WA_ACCEPTANCE"]) / "test_acceptance.py"
    spec = importlib.util.spec_from_file_location("work_agent_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
    try:
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    except SystemExit as error:
        print(f"Acceptance module exited before reporting results: {error}", file=sys.stderr)
        return 1
    if not result.testsRun:
        print("Acceptance module contained no tests", file=sys.stderr)
        return 1
    if result.skipped or result.expectedFailures:
        print("All acceptance tests must run and pass", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_tests())
