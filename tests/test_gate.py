"""Exercise the public gate in local Git repositories, without simulated agents."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from work_agent import storage
from work_agent.evidence import GateError
from work_agent.storage import temporary, temporary_root

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "lower_bound"
GOOD = "from bisect import bisect_left as lower_bound\n"


class DeliveryGate(unittest.TestCase):
    def setUp(self):
        temp = temporary("gate-fixture-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.base = self.commit("base")
        self.source = self.repo / "search.py"
        self.source.write_text(GOOD)
        self.sha = self.commit("candidate")
        self.task = self.root / "独立验收"
        shutil.copytree(EXAMPLE, self.task, ignore=shutil.ignore_patterns("__pycache__"))
        self.contract = self.task / "contract.json"
        self.suite = self.task / "acceptance" / "test_acceptance.py"
        self.doc = dict(json.loads(self.contract.read_text()), base=self.base)
        self.contract.write_text(json.dumps(self.doc, ensure_ascii=False))
        self.out = self.root / "evidence"

    def git(self, *args):
        return subprocess.check_output([
            "git", "-C", self.repo, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
            "-c", "commit.gpgSign=false", "-c", "core.hooksPath=" + os.devnull, *args
        ], text=True).strip()

    def commit(self, label):
        self.git("add", "--all")
        self.git("commit", "--allow-empty", "-qm", label)
        return self.git("rev-parse", "HEAD")

    def cli(self, *args, ok=True, env=None):
        process = subprocess.run([sys.executable, "-B", "-m", "work_agent", *args], cwd=ROOT,
                                 capture_output=True, text=True, timeout=15, env=env)
        details = process.stdout + process.stderr
        if not ok:
            self.assertNotEqual(process.returncode, 0, details)
            self.assertNotIn('"passed"', process.stdout)
            return process
        self.assertEqual(process.returncode, 0, details)
        return json.loads(process.stdout)

    def check(self, **kwargs):
        return self.cli("check", "--repo", self.repo, "--task", self.task, "--out", self.out, **kwargs)

    def verify(self, **kwargs):
        return self.cli("verify", "--out", self.out, **kwargs)

    def measure(self):
        result = self.check()
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["candidate"], self.sha)
        raw = (self.out / "report.json").read_bytes()
        self.assertEqual(result["report_sha256"], hashlib.sha256(raw).hexdigest())
        report = json.loads(raw)
        self.assertEqual(report["exit_code"], 0)
        self.assertIs(report["timed_out"], False)
        self.assertEqual(report["tests_passed"], 3)
        stdout = (self.out / "runner.stdout").read_text()
        self.assertIn("oracle cases=392, translation checks=392, duplication checks=392", stdout)
        self.assertIn("actual 10;", stdout)
        self.assertIn("scope: only search.py changed", stdout)
        self.assertEqual(self.git("diff", "--name-only", self.base, self.sha), "search.py")
        self.assertEqual(self.git("status", "--porcelain"), "")
        return dict(candidate=self.sha, report_sha256=result["report_sha256"], verdict="pass",
                    evidence={"position": "392 cases and two transformations each, runner.stdout",
                              "reads": "10 indexed reads <= 11, runner.stdout",
                              "scope": "git diff --name-only returned search.py"})

    def review(self, data):
        (self.out / "review.json").write_text(json.dumps(data))

    def audit(self, path, *options, **kwargs):
        return self.cli("verify", "--offline", "--out", path, *options, **kwargs)

    def test_workspace_and_default_persistence(self):
        home = self.root / "test home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), TMPDIR=str(home), TEMP=str(home), TMP=str(home))
        layout = self.cli("workspace", "--repo", self.repo, env=env)
        root = Path(layout["root"])
        self.assertEqual(root.parent, temporary_root())
        self.assertRegex(root.name, r"_\d{8}_\d{6}$")
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual(layout["base"], self.sha)
        for key in ("work", "task", "scratch"):
            self.assertEqual(Path(layout[key]), root / key)
            self.assertTrue((root / key).is_dir())
        self.assertTrue((root / "task/acceptance").is_dir())
        self.assertEqual(self.git("-C", layout["work"], "remote"), "")
        (root / "work/search.py").write_text("# experimental")
        self.assertEqual(self.source.read_text(), GOOD)

        self.suite.write_text(dedent("""
            import os, sys, tempfile, unittest
            from pathlib import Path
            class Check(unittest.TestCase):
                def test_private(self):
                    scratch = Path(tempfile.gettempdir()).resolve()
                    for key in ("TMPDIR", "TMP", "TEMP"):
                        self.assertEqual(Path(os.environ[key]).resolve(), scratch)
                    for path in (scratch, Path.cwd(), Path(sys.pycache_prefix),
                                 Path(os.environ["WA_SPEC"]), Path(os.environ["WA_ACCEPTANCE"])):
                        self.assertIn(scratch.parent, path.parents)
                        self.assertIn(Path("/tmp/work-agent").resolve(), path.parents)
                    (scratch / "intermediate").touch()
                    print(scratch)
        """))
        paths = []
        for _ in range(2):
            result = self.cli("check", "--repo", self.repo, "--task", self.task, env=env)
            out = Path(result["out"])
            self.assertEqual(out.parent, home / ".work-agent/runs")
            for parent in (out, out.parent, out.parent.parent):
                self.assertEqual(parent.stat().st_mode & 0o777, 0o700)
            self.assertFalse(Path((out / "runner.stdout").read_text().strip()).exists())
            self.assertFalse((out / "candidate").exists())
            paths.append(out)
        self.assertNotEqual(*paths)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.source.write_text("# dirty")
        self.cli("workspace", "--repo", self.repo, ok=False)

    def test_roots_never_follow_links_or_change_other_users_directories(self):
        target = self.root / "another directory"
        target.mkdir()
        target.chmod(0o755)
        link = self.root / ".work-agent"
        link.symlink_to(target)
        with patch.object(storage, "_TEMP_ROOT", link), self.assertRaises(OSError):
            temporary_root()
        with patch.object(storage, "_TEMP_ROOT", target), patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(GateError, "another user"):
                temporary_root()
        env = dict(os.environ, HOME=str(self.root))
        self.cli("check", "--repo", self.repo, "--task", self.task, env=env, ok=False)
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertFalse(list(target.iterdir()))

    def test_audit_after_migration_without_git_source_or_task(self):
        fixture = self.suite.parent / "fixture"
        fixture.write_text("portable")
        (self.suite.parent / "link").symlink_to("./fixture")
        self.review(self.measure())
        self.audit(self.out, ok=False)
        archive = self.root / "portable.tar.gz"
        self.cli("archive", "--out", self.out, "--file", archive, ok=False)
        self.assertFalse(archive.exists())
        pin = self.verify()["decision_sha256"]
        self.assertEqual(pin, hashlib.sha256((self.out / "decision.json").read_bytes()).hexdigest())
        shutil.rmtree(self.repo)
        shutil.rmtree(self.task)
        self.verify(ok=False)
        moved = self.out.rename(self.root / "迁移 copy")
        self.cli("verify", "--out", moved, ok=False)
        for path in moved.rglob("*"):
            if path.is_file() and not path.is_symlink():
                path.chmod(path.stat().st_mode & ~0o222)
        env = dict(os.environ, PATH="", HOME=str(self.root / "no-home"))
        args = ("--decision-sha256", pin)
        verified = self.audit(moved, *args, env=env)
        self.assertEqual(verified, dict(status="verified", verdict="passed", candidate=self.sha, decision_sha256=pin))
        result = self.cli("archive", "--out", moved, "--file", archive, *args, env=env)
        self.assertEqual(result["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        with tarfile.open(archive, "r:gz") as tar:
            self.assertFalse(any(".git" in Path(name).parts for name in tar.getnames()))
            self.assertTrue(tar.getmember("acceptance/link").issym())
        self.cli("archive", "--out", moved, "--file", archive, ok=False)
        shutil.rmtree(moved)
        self.assertEqual(self.audit(archive, *args, env=env), verified)
        self.audit(archive, "--decision-sha256", "0" * 64, ok=False)
        archive.write_bytes(archive.read_bytes()[:-2])
        self.audit(archive, ok=False)

    def test_execution_writes_cannot_become_part_of_the_record(self):
        self.suite.write_text(dedent("""
            import unittest
            from pathlib import Path
            class Check(unittest.TestCase):
                def test_side_effect(self):
                    Path(__file__).with_name("scratch").write_text("temporary")
        """))
        self.check(ok=False)
        self.assertFalse((self.out / "acceptance/scratch").exists())
        self.assertEqual(json.loads((self.out / "report.json").read_bytes())["status"], "error")
        self.audit(self.out, ok=False)
        self.verify(ok=False)

    def test_offline_checks_all_snapshots_and_rejects_unsafe_archives(self):
        self.review(self.measure())
        self.verify()
        for name in ("executor/acceptance.py", "executor/gate.py", "acceptance/test_acceptance.py", "contract.json",
                     "candidate.diff", "runner.tests", "runner.stdout", "runner.stderr", "completion.json",
                     "report.json", "review.json", "decision.json"):
            with self.subTest(name=name):
                path = self.out / name
                original = path.read_bytes()
                path.unlink()
                self.audit(self.out, ok=False)
                path.write_bytes(original + b"!")
                self.audit(self.out, ok=False)
                path.write_bytes(original)
        extra = self.out / "unexpected"
        extra.touch()
        self.audit(self.out, ok=False)
        extra.unlink()
        self.assertEqual(self.audit(self.out)["verdict"], "passed")
        archive = self.root / "unsafe.tar.gz"
        outside = self.root / "outside"
        for name, kind in (("../escape", tarfile.REGTYPE), (str(outside), tarfile.REGTYPE),
                           ("acceptance/escape", tarfile.SYMTYPE), ("acceptance/device", tarfile.CHRTYPE),
                           ("contract.json", tarfile.REGTYPE), ("acceptance/alias", tarfile.LNKTYPE)):
            with self.subTest(name=name):
                with tarfile.open(archive, "w:gz") as tar:
                    for path in self.out.iterdir():
                        tar.add(path, arcname=path.name)
                    item = tarfile.TarInfo(name)
                    item.type = kind
                    item.linkname = str(outside)
                    tar.addfile(item)
                self.audit(archive, ok=False)
                self.assertFalse(outside.exists())

    def test_failed_test_and_independent_rejection_remain_failed_in_archives(self):
        for reason in ("review", "test"):
            self.out = self.root / reason
            if reason == "review":
                self.review(dict(self.measure(), verdict="fail"))
                self.verify(ok=False)
            else:
                self.source.write_text("def lower_bound(a, x): return 0")
                self.commit("incorrect")
                self.check(ok=False)
            self.assertEqual(self.audit(self.out)["verdict"], "failed")
            archive = self.root / (reason + ".tar.gz")
            self.cli("archive", "--out", self.out, "--file", archive)
            self.assertEqual(self.audit(archive)["verdict"], "failed")
            self.verify(ok=False)

    def test_example_failure_then_fix_preserves_evidence(self):
        self.source.write_text("def lower_bound(a, x):\n    return next((i for i, v in enumerate(a) if v >= x), len(a))\n")
        first = self.commit("linear")
        self.check(ok=False)
        evidence = self.out / "report.json"
        original = evidence.read_bytes()
        self.assertEqual(json.loads(original)["candidate"], first)
        self.assertIn("actual 1024;", (self.out / "runner.stdout").read_text())
        self.review(dict(candidate=first, report_sha256=hashlib.sha256(original).hexdigest(),
                         verdict="pass", evidence=dict.fromkeys(("position", "reads", "scope"), "manual")))
        self.verify(ok=False)
        self.check(ok=False)
        self.source.write_text(GOOD)
        self.sha = self.commit("repair")
        self.out = self.root / "repaired"
        verdict = self.measure()
        self.verify(ok=False)
        self.review(verdict)
        self.assertEqual(self.verify()["status"], "passed")
        self.assertEqual(self.verify()["candidate"], self.sha)
        self.assertEqual(evidence.read_bytes(), original)

    def test_review_binds_one_measurement_and_all_terms(self):
        good = self.measure()
        for change in ({"candidate": self.base}, {"report_sha256": "0" * 64}, {"verdict": "ok"},
                       {"evidence": {"position": "tested", "reads": "10"}},
                       {"evidence": dict(good["evidence"], scope=" ")},
                       {"evidence": dict(good["evidence"], unknown="extra")}):
            with self.subTest(change=change):
                self.review(dict(good, **change))
                self.verify(ok=False)
        self.review(dict(good, verdict="fail"))
        self.verify(ok=False)
        self.assertTrue((self.out / "decision.json").is_file())
        self.review(good)
        self.verify(ok=False)
        (self.out / "decision.json").unlink()
        self.verify(ok=False)

    def test_review_cannot_be_reused_for_another_run_at_same_sha(self):
        first = self.measure()
        self.out = self.root / "second"
        second = self.measure()
        self.assertNotEqual(first["report_sha256"], second["report_sha256"])
        self.review(first)
        self.verify(ok=False)
        self.review(second)
        self.assertEqual(self.verify()["status"], "passed")

    def test_reverify_detects_drift_even_after_acceptance(self):
        self.review(self.measure())
        self.assertEqual(self.verify()["status"], "passed")
        files = ["candidate.diff", "runner.stdout", "runner.stderr", "runner.tests", "completion.json",
                 "report.json", "contract.json", "acceptance/test_acceptance.py", "review.json", "decision.json"]
        for path in [self.contract, self.suite, self.source] + [self.out / name for name in files]:
            with self.subTest(path=path):
                original = path.read_bytes()
                try:
                    if path.name == "decision.json":
                        decision = json.loads(original)
                        self.assertEqual(decision["status"], "passed")
                        path.write_text(json.dumps(dict(decision, status="failed")))
                    else:
                        path.write_bytes(original + b" ")
                    self.verify(ok=False)
                finally:
                    path.write_bytes(original)
        self.assertEqual(self.verify()["status"], "passed")
        self.commit("new HEAD with identical tree")
        self.verify(ok=False)

    def test_invalid_contract_and_unrelated_revision(self):
        original = self.contract.read_text()
        self.git("checkout", "-q", "--orphan", "unrelated")
        foreign = self.commit("other history")
        self.git("checkout", "-q", "--detach", self.sha)
        for n, change in enumerate(({"goal": " "}, {"acceptance": {}}, {"base": self.base[:7]},
                                    {"base": foreign}, {"constraints": {"position": "duplicate"}},
                                    {"constraints": {"no": 1}}, {"work_command": ["unused"]},
                                    original.replace('"goal":', '"goal":"shadow","goal":'))):
            with self.subTest(change=change):
                self.out = self.root / str(n)
                self.contract.write_text(change if isinstance(change, str) else json.dumps(dict(self.doc, **change)))
                self.check(ok=False)

    def test_no_overwrite_no_candidate_control_of_tests(self):
        self.out = self.repo / "evidence"
        self.check(ok=False)
        self.assertFalse(self.out.exists())
        self.out = self.task / "inside"
        self.check(ok=False)
        self.assertFalse(self.out.exists())
        self.out = self.root / "outside"
        helper = self.task / "acceptance" / "helper"
        helper.symlink_to(self.source)
        self.check(ok=False)

    def test_failure_modes_leave_no_approved_candidate(self):
        cases = {
            "early": "import os\nos._exit(0)",
            "empty": "import unittest",
            "skipped": "import unittest\nclass Checks(unittest.TestCase):\n @unittest.skip('x')\n def test_it(self): pass",
            "xfail": "import unittest\nclass Checks(unittest.TestCase):\n @unittest.expectedFailure\n def test_it(self): self.fail()",
            "stop": """import unittest
class Checks(unittest.TestCase):
    def run(self, result):
        super().run(result)
        result.stop()
    def test_a(self): pass
    def test_b(self): self.fail()
""",
            "changed": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("search.py").write_text("different")
""",
            "patch": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("../candidate.diff").write_text("replaced")
""",
            "preapproved": """import unittest
from pathlib import Path
class Checks(unittest.TestCase):
    def test_it(self): Path("../review.json").write_text("{}")
""",
            "timeout": "import time\ntime.sleep(15)",
        }
        for label, source in cases.items():
            with self.subTest(label=label):
                self.out = self.root / label
                self.suite.write_text(source + "\n")
                self.cli("check", "--repo", self.repo, "--task", self.task, "--out", self.out,
                         "--timeout", "1", ok=False)
                self.verify(ok=False)
                self.assertEqual(self.source.read_text(), GOOD)
        self.assertIs(json.loads((self.root / "timeout/report.json").read_text())["timed_out"], True)

    def test_isolation_and_log_redaction(self):
        self.suite.write_text(dedent("""
            import os, unittest, sys
            from pathlib import Path
            class Checks(unittest.TestCase):
                def test_it(self):
                    Path("generated.txt").touch()
                    secret = os.getenv("EXAMPLE_TOKEN", "not provided")
                    print("observed: " + secret)
                    sys.stderr.write("x" * 65530 + secret + " tail")
                    print("warning", file=sys.stderr)
        """))
        secret = "synth-" + os.urandom(16).hex()
        output = self.check(env=dict(os.environ, EXAMPLE_TOKEN=secret))
        self.assertEqual(output["status"], "review")
        self.assertFalse((self.repo / "generated.txt").exists())
        self.assertIn("observed:", (self.out / "runner.stdout").read_text())
        self.assertIn("warning", (self.out / "runner.stderr").read_text())
        self.assertIn("xxx[REDACTED] tail", (self.out / "runner.stderr").read_text())
        for path in self.out.iterdir():
            if path.is_file():
                self.assertNotIn(secret.encode(), path.read_bytes(), path.name)

    def test_unexecuted_checks_and_module_errors_block_delivery(self):
        cases = {
            "async": ("async def test_bad(self): self.fail()", "coroutine"),
            "returned": ("def test_bad(self): return False", "bool"),
            "generator": ("def test_bad(self): yield False", "generator"),
            "setup": ("def test_ok(self): pass\ndef setUpModule(): raise ValueError('setup failed')", "setup failed"),
            "teardown": ("def test_ok(self): pass\ndef tearDownModule(): raise ValueError('cleanup failed')", "cleanup failed"),
        }
        for name, (body, cause) in cases.items():
            with self.subTest(name=name):
                self.out = self.root / name
                self.suite.write_text("import unittest\nclass Checks(unittest.TestCase):\n    " + body + "\n")
                self.check(ok=False)
                self.assertIn(cause, (self.out / "runner.stderr").read_text())
                self.verify(ok=False)

    def test_python_uses_sources_even_when_cached_bytecode_appears_current(self):
        import py_compile
        # Same size + timestamp makes an old cache look valid even with python -B.
        for where in ("entry", "helper", "candidate"):
            with self.subTest(where=where):
                self.out = self.root / where
                module = self.suite if where == "entry" else (
                    self.suite.parent / "helper.py" if where == "helper" else self.source)
                if where == "entry":
                    src = "import unittest\nclass T(unittest.TestCase):\n def test_value(self): self.assertEqual(1, 1)\n"
                else:
                    src = "VALUE = 1\n"
                    self.suite.write_text(f"import unittest, {module.stem}\nclass T(unittest.TestCase):\n"
                                          f" def test_value(self): self.assertEqual(1, {module.stem}.VALUE)\n")
                module.write_text(src)
                stamp = module.stat().st_mtime_ns
                cache = module.parent / "__pycache__" / f"{module.stem}.{sys.implementation.cache_tag}.pyc"
                py_compile.compile(str(module), cfile=str(cache), doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
                module.write_text(src.replace("1)", "2)") if where == "entry" else "VALUE = 2\n")
                os.utime(module, ns=(stamp, stamp))
                if where == "candidate":
                    self.git("add", "-f", cache)
                    self.commit("candidate with cache")
                self.check(ok=False)
                self.assertIn("1 != 2", (self.out / "runner.stderr").read_text())
                if where != "candidate":
                    cache.unlink()  # The child below must detect a cache in the Git snapshot alone.

        # A black-box Python command must use the same source as the in-process import.
        self.suite.write_text(dedent("""
            import subprocess, sys, unittest
            class CLI(unittest.TestCase):
                def test_value(self):
                    value = subprocess.check_output(
                        [sys.executable, "-B", "-c", "import search; print(search.VALUE)"])
                    self.assertEqual(1, int(value))
        """))
        self.out = self.root / "child"
        self.check(ok=False)
        self.assertIn("1 != 2", (self.out / "runner.stderr").read_text())

    def test_module_fixture_and_real_async_assertions_run(self):
        self.suite.write_text(dedent("""
            import unittest
            def setUpModule():
                global prepared
                prepared = True
            class Checks(unittest.IsolatedAsyncioTestCase):
                async def test_async(self):
                    self.assertTrue(prepared)
                    print("awaited")
        """))
        self.assertEqual(self.check()["status"], "review")
        self.assertIn("awaited", (self.out / "runner.stdout").read_text())
        self.out = self.root / "bad-async"
        self.suite.write_text(self.suite.read_text().replace("assertTrue", "assertFalse"))
        self.check(ok=False)
        self.assertIn("True is not false", (self.out / "runner.stderr").read_text())

    def test_equal_counts_do_not_hide_a_repeated_test_and_an_omission(self):
        self.suite.write_text(dedent("""
            import unittest
            class Cases(unittest.TestCase):
                def test_ok(self): pass
                def test_bad(self): self.fail()
            class BrokenSuite(unittest.TestSuite):
                def run(self, result, debug=False):
                    for _ in self:
                        Cases("test_ok")(result)
                    return result
            def load_tests(loader, tests, pattern):
                return BrokenSuite([Cases("test_ok"), Cases("test_bad")])
        """))
        self.check(ok=False)
        self.assertIn("test IDs", (self.out / "runner.stderr").read_text())
        self.assertIs(json.loads((self.out / "completion.json").read_bytes())["plan_matched"], False)
        self.verify(ok=False)

    def test_batch_diagnostics_and_case_journal(self):
        source = dedent("""
            import os, unittest
            class Batch(unittest.TestCase): pass
            def make(n):
                def case(self): self.assertNotEqual(n, BAD, f"witness-{n}")
                return case
            for n in range(128):
                setattr(Batch, f"test_case_{n:03d}", make(n))
            setattr(Batch, "test_" + os.environ["FIXTURE_TOKEN"], make(128))
        """)
        secret = "example_" + os.urandom(16).hex()
        for bad in (-1, 47):
            with self.subTest(bad=bad):
                self.suite.write_text(source.replace("BAD", str(bad)))
                self.out = self.root / f"batch{bad}"
                self.check(ok=bad < 0, env=dict(os.environ, FIXTURE_TOKEN=secret))
                journal = (self.out / "runner.tests").read_text().splitlines()
                self.assertEqual(len(journal), 129)
                self.assertTrue(any(row.endswith("test_case_127") for row in journal))
                self.assertIn("work_agent_acceptance.Batch.test_[REDACTED]", journal)
                diagnostics = (self.out / "runner.stderr").read_text()
                self.assertNotIn("test_case_127", diagnostics)
                if bad >= 0:
                    self.assertIn("witness-47", diagnostics)
                else:
                    self.assertIn("Ran 129 tests", diagnostics)

    def test_detached_candidate_keeps_base_history_without_other_branches(self):
        self.source.write_text("# only on another branch\n")
        unrelated = self.commit("unrelated change")
        self.git("checkout", "-q", "--detach", self.sha)
        self.source.write_text(GOOD + "# unpublished\n")
        self.sha = self.commit("detached candidate")
        self.suite.write_text(self.suite.read_text() + dedent(f"""
            def setUpModule():
                import subprocess
                def git(*args):
                    return subprocess.check_output(["git", *args], text=True).strip()
                if git("rev-parse", "HEAD") != "{self.sha}" or git("remote"):
                    raise AssertionError("expected the exact candidate with no remote")
                git("merge-base", "--is-ancestor", "{self.base}", "{self.sha}")
                if "{unrelated}" in git("rev-list", "--all").splitlines():
                    raise AssertionError("unrelated commit copied")
                print("detached history verified")
        """))
        self.review(self.measure())
        self.assertEqual(self.verify()["status"], "passed")
        self.assertIn("detached history verified", (self.out / "runner.stdout").read_text())
        self.assertFalse((self.out / "candidate").exists())

    def test_silent_fixtures_and_incomplete_cases_have_diagnostics(self):
        tests = {
            "setup": ("async def setUp(self): self.fail()\n    def test_it(self): pass", "setUp"),
            "class": ("@classmethod\n    def tearDownClass(cls): yield True\n    def test_it(self): pass", "tearDownClass"),
            "module": ("def test_it(self): pass\nasync def setUpModule(): pass", "setUpModule"),
            "skip": ("@unittest.skip('offline fixture missing')\n    def test_it(self): pass", "offline fixture missing"),
            "xfail": ("@unittest.expectedFailure\n    def test_it(self): self.fail()", "Checks.test_it"),
        }
        for name, (code, clue) in tests.items():
            with self.subTest(name=name):
                self.out = self.root / name
                self.suite.write_text("import unittest\nclass Checks(unittest.TestCase):\n    " + code + "\n")
                self.check(ok=False)
                self.assertIn(clue, (self.out / "runner.stderr").read_text())

    def test_example_rejects_out_of_scope_change_despite_correct_results(self):
        extra = self.repo / "other" / "search.py"
        extra.parent.mkdir()
        extra.write_text("# same basename, outside contract\n")
        self.commit("extra file")
        self.check(ok=False)
        self.assertIn("actual 10;", (self.out / "runner.stdout").read_text())
        self.assertIn("other/search.py", (self.out / "runner.stderr").read_text())
        self.verify(ok=False)

    @unittest.skipUnless(os.name == "posix", "process groups and selectable pipes")
    def test_deadline_includes_pipes_held_after_successful_runner_exit(self):
        self.suite.write_text(dedent("""
            import subprocess, sys, unittest
            class Checks(unittest.TestCase):
                def test_child(self):
                    subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(3)"],
                                     start_new_session=True)
                    print("observed before timeout")
        """))
        self.cli("check", "--repo", self.repo, "--task", self.task, "--out", self.out, "--timeout", "1", ok=False)
        report = json.loads((self.out / "report.json").read_bytes())
        self.assertEqual((report["status"], report["exit_code"], report["tests_passed"]), ("failed", 124, 1))
        self.assertIs(report["timed_out"], True)
        self.assertIn("observed before timeout", (self.out / "runner.stdout").read_text())
        self.verify(ok=False)
        self.assertEqual(self.audit(self.out)["verdict"], "failed")


if __name__ == "__main__":
    unittest.main()
