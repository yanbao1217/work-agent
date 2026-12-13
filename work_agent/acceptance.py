"""Fixed unittest executor. Only this harness writes the private completion receipt."""

import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path


class Result(unittest.TextTestResult):
    passed = completed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1

    def stopTest(self, test):
        super().stopTest(test)
        self.completed += 1


def main():
    receipt = Path(sys.argv.pop())
    sha = os.environ["WA_CANDIDATE_SHA"]
    path = Path(os.environ["WA_ACCEPTANCE"]) / "test_acceptance.py"
    spec = importlib.util.spec_from_file_location("work_agent_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    sys.path[:0] = [str(path.parent), str(Path.cwd()), str(Path.cwd() / "src")]
    try:
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        planned = suite.countTestCases()
        result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    except SystemExit as exc:
        print(f"Acceptance exited before reporting results: {exc}", file=sys.stderr)
        return 1
    proof = dict(candidate=sha, planned=planned, started=result.testsRun, completed=result.completed, passed=result.passed,
                 failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                 expected_failures=len(result.expectedFailures), unexpected_successes=len(result.unexpectedSuccesses))
    with receipt.open("x", encoding="utf-8") as target:
        json.dump(proof, target)
    return 0 if (planned > 0 and planned == result.testsRun == result.completed == result.passed
                 and result.wasSuccessful() and not result.skipped and not result.expectedFailures) else 1


if __name__ == "__main__":
    sys.exit(main())
