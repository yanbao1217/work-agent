"""Fixed unittest executor. Only this harness writes the private completion receipt."""

import importlib.util
import inspect
import json
import os
import sys
import unittest
from collections import Counter
from functools import partial, wraps
from pathlib import Path


def check_return(value):
    # A normal TestCase silently discards coroutines, generators and False on older Python.
    if value is not None:
        if inspect.iscoroutine(value):
            value.close()
        raise AssertionError(f"test returned {type(value).__name__}, expected None; "
                             "use assertions and IsolatedAsyncioTestCase for async tests")


def checked(test, method):
    if inspect.iscoroutinefunction(method) and isinstance(test, unittest.IsolatedAsyncioTestCase):
        @wraps(method)
        async def run():
            check_return(await method())
    else:
        @wraps(method)
        def run():
            check_return(method())
    return run


def check_fixtures(owner, *names):
    # unittest never awaits these hooks or iterates a generator fixture.
    for name in names:
        hook = getattr(owner, name, None)
        if inspect.iscoroutinefunction(hook) or inspect.isgeneratorfunction(hook) or inspect.isasyncgenfunction(hook):
            raise TypeError(f"{owner.__name__}.{name} must be synchronous and cannot yield")


def case_ids(suite, seen):
    for item in suite:
        if isinstance(item, unittest.BaseTestSuite):
            yield from case_ids(item, seen)
        else:
            cls = type(item)
            if cls not in seen:
                check_fixtures(sys.modules.get(cls.__module__), "setUpModule", "tearDownModule")
                check_fixtures(cls, "setUpClass", "tearDownClass", "setUp", "tearDown")
                seen.add(cls)
            yield item.id()


class Result(unittest.TextTestResult):
    passed = completed = 0

    def __init__(self, *args, journal, redactions, remaining, **kwargs):
        super().__init__(*args, **kwargs)
        self.journal, self.redactions, self.remaining = journal, redactions, remaining

    def startTest(self, test):
        super().startTest(test)
        raw = test.id().encode("utf-8", errors="backslashreplace")
        case_id = self.redactions.sub(b"[REDACTED]", raw)
        self.journal.write(case_id.replace(b"\r", b"\\r").replace(b"\n", b"\\n") + b"\n")
        name = "_testFunc" if isinstance(test, unittest.FunctionTestCase) else test._testMethodName
        self.original = (name, vars(test).get(name))
        setattr(test, name, checked(test, getattr(test, name)))

    def addSuccess(self, test):
        super().addSuccess(test)
        self.remaining[test.id()] -= 1
        self.passed += 1

    def stopTest(self, test):
        name, original = self.original
        if original is None:
            delattr(test, name)
        else:
            setattr(test, name, original)
        super().stopTest(test)
        self.completed += 1


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # unittest resolves module fixtures through sys.modules
    spec.loader.exec_module(module)
    return module


def main():
    receipt = Path(sys.argv.pop())
    evidence = load("_gate_evidence", Path(__file__).with_name("evidence.py"))
    redactions, _ = evidence.credential_pattern()
    # This -I runner ignores Python environment variables. Redirect cache reads before imports.
    sys.pycache_prefix = str(receipt.parent / "bytecode")
    sha = os.environ["WA_CANDIDATE_SHA"]
    path = Path(os.environ["WA_ACCEPTANCE"]) / "test_acceptance.py"
    sys.path[:0] = [str(path.parent), str(Path.cwd()), str(Path.cwd() / "src")]
    try:
        module = load("work_agent_acceptance", path)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        planned = suite.countTestCases()
        remaining = Counter(case_ids(suite, set()))
        with receipt.with_name("runner.tests").open("xb", buffering=0) as journal:
            factory = partial(Result, journal=journal, redactions=redactions, remaining=remaining)
            result = unittest.TextTestRunner(verbosity=0, resultclass=factory).run(suite)
    except SystemExit as exc:
        print(f"Acceptance exited before reporting results: {exc}", file=sys.stderr)
        return 1
    for test, reason in result.skipped:
        print(f"Skipped {test.id()}: {reason}", file=sys.stderr)
    for test, _ in result.expectedFailures:
        print(f"Expected failure: {test.id()}", file=sys.stderr)
    matched = not any(remaining.values())
    proof = dict(candidate=sha, plan_matched=matched, planned=planned, started=result.testsRun,
                 completed=result.completed, passed=result.passed,
                 failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                 expected_failures=len(result.expectedFailures), unexpected_successes=len(result.unexpectedSuccesses))
    with receipt.open("x", encoding="utf-8") as target:
        json.dump(proof, target)
    if planned == result.passed and not matched:
        print("Successful test IDs differ from the discovered plan", file=sys.stderr)
        return 1
    return 0 if (planned > 0 and planned == result.testsRun == result.completed == result.passed
                 and result.wasSuccessful() and not result.skipped and not result.expectedFailures) else 1


if __name__ == "__main__":
    sys.exit(main())
