"""Run the native acceptance suite and attest to its completed, successful cases."""

import hashlib
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path


class Progress:
    """Hash only bytes written by TextTestRunner, separately from test diagnostics."""

    def __init__(self, stream):
        self.stream = stream.buffer
        self.digest = hashlib.sha256()

    def write(self, text):
        data = text.encode("utf-8", "backslashreplace")
        self.stream.write(data)
        self.digest.update(data)

    def flush(self):
        self.stream.flush()


class Result(unittest.TextTestResult):
    passed = 0
    finished = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1

    def stopTest(self, test):
        super().stopTest(test)
        self.finished += 1


def run_tests():
    path = Path(os.environ["WA_ACCEPTANCE"]) / "test_acceptance.py"
    receipt = Path(os.environ["WA_COMPLETION"])
    candidate = os.environ["WA_CANDIDATE_SHA"]
    progress = Progress(sys.stderr)
    spec = importlib.util.spec_from_file_location("work_agent_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
    try:
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        planned = suite.countTestCases()
        result = unittest.TextTestRunner(stream=progress, verbosity=2, resultclass=Result).run(suite)
    except SystemExit as error:
        print(f"Acceptance module exited before reporting results: {error}", file=sys.stderr)
        return 1
    if not result.wasSuccessful() or result.skipped or result.expectedFailures:
        print("All acceptance tests must run and pass", file=sys.stderr)
        return 1
    if not (planned > 0 and planned == result.testsRun == result.finished == result.passed):
        print(f"Acceptance planned {planned} tests and completed {result.passed} successfully", file=sys.stderr)
        return 1
    proof = dict(candidate=candidate, planned=planned, passed=result.passed, progress_sha256=progress.digest.hexdigest())
    with receipt.open("x", encoding="utf-8") as output:
        json.dump(proof, output)
    return 0


if __name__ == "__main__":
    sys.exit(run_tests())
