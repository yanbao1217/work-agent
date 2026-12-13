"""Keep the historical benchmark honest when both sides have the same capabilities."""

import contextlib
from datetime import datetime
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from testing import compare_tasks as compare


class TaskComparison(unittest.TestCase):
    def test_clean_head_compared_to_itself(self):
        history = subprocess.run(["git", "cat-file", "-e", compare.CHANGE + "^{commit}"], cwd=compare.ROOT,
                                 capture_output=True)
        if history.returncode:
            self.skipTest("benchmark needs the fixed Git change in local history")
        with tempfile.TemporaryDirectory(suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as temp:
            # Evaluate the same clean revision even while the benchmark script itself is being edited.
            clone = Path(temp) / "candidate"
            compare.git(temp, "clone", "--quiet", "--no-local", "--", compare.ROOT, clone)
            with patch.object(compare, "ROOT", clone), patch.object(sys, "argv", ["compare", "--base", "HEAD", "--repeat", "1"]):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    compare.main()
        rows = json.loads(output.getvalue())
        self.assertEqual(rows["candidate"], rows["baseline"])
        self.assertFalse(rows["candidate_dirty"])
        for task in ("pr_task", "native_task"):
            a, b = (rows[task][side][0] for side in ("before", "after"))
            for key in ("method", "outcome", "python_calls", "handoff"):
                self.assertEqual(a[key], b[key], (task, key))
            if task == "pr_task":
                self.assertEqual(a["inventory"], b["inventory"])
                calls = (1 if a["inventory"] == "collect" else 2) + (1 if a["method"] == "batch" else len(compare.FILES))
                self.assertEqual(a["python_calls"], calls)
            else:
                self.assertEqual(a["review_file"], b["review_file"])
                self.assertEqual(a["by_stage"], b["by_stage"])
                self.assertEqual(len(a["by_stage"]), 7)
                self.assertEqual(sum(a["by_stage"].values()), a["handoff"])
                self.assertGreater(a["by_stage"]["feedback"], 0)
                self.assertEqual(a["python_calls"], 11)
                for sample in (a, b):
                    first, second = sample["review_material"]
                    self.assertTrue(first["read_stderr"])
                    self.assertEqual(first["full"], first["selected"])
                    self.assertGreater(second["selected"], 0)
                    self.assertLessEqual(second["selected"], second["full"])
                    self.assertLess(first["focused"], first["selected"])
                    if second["read_stderr"]:  # A successful clean HEAD run may predate verified completions.
                        self.assertEqual(second["focused"], second["selected"])
                    else:
                        self.assertLess(second["focused"], second["selected"])
                self.assertEqual([r["focused"] for r in a["review_material"]],
                                 [r["focused"] for r in b["review_material"]])

    def test_counted_review_material_keeps_metrics_and_nonprogress_logs(self):
        with tempfile.TemporaryDirectory(suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as temp:
            run = Path(temp)
            facts = dict(exit_code=0, timed_out=False, tests_passed=1, stderr_is_progress=True)
            for number in (1, 2):
                folder = run / f"iteration-{number:03d}"
                folder.mkdir()
                for name, text in (("candidate.diff", "full"), ("runner.stdout", "metric"), ("runner.stderr", "log")):
                    (folder / name).write_text(text)
                (folder / "results.json").write_text(json.dumps(dict(facts, candidate=str(number))))
            (folder / "delta.diff").write_text("x")
            for change in ({}, {"tests_passed": True}, {"tests_passed": 2}, {"stderr_is_progress": False},
                           {"timed_out": True}, {"exit_code": 1}):
                raw = json.dumps(dict(facts, candidate="2", delta_from="1") | change)
                (folder / "results.json").write_text(raw)
                first, second = compare.review_material(compare.ROOT, run, len)
                self.assertEqual(first["full"] - first["selected"], len("log"))
                self.assertEqual(second["read_stderr"], bool(change))
                self.assertEqual(second["selected"], len(raw + "metric" + "x") + (len("log") if change else 0))
                for row in (first, second):
                    self.assertEqual(row["focused"], row["selected"])  # Legacy layout has no metadata prefix.

    def test_focused_material_counts_literal_sed_output_and_all_selected_evidence(self):
        with tempfile.TemporaryDirectory(suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as temp:
            run = Path(temp) / "验收 空间"
            metadata = dict(argv=["python3", str(run / "固定 执行器")], cwd=str(run), stdout="out", stderr="err")
            expected = []
            for number in (1, 2):
                folder = run / f"iteration-{number:03d}"
                folder.mkdir(parents=True)
                facts = dict(metadata, timed_out=False, exit_code=2 - number, candidate=str(number) * 40)
                if number == 2:
                    facts.update(delta_from="1" * 40, tests_passed=1, stderr_is_progress=True)
                result = folder / "results.json"
                result.write_text(json.dumps(facts, indent=2, ensure_ascii=number == 1) + "\n")
                snippet = subprocess.check_output(["sed", "-n", '/^  "timed_out":/,$p', str(result)]).decode()
                self.assertEqual(compare.focused_result(result.read_text(), facts), snippet)
                for name, text in (("candidate.diff", "full"), ("delta.diff", "d"),
                                   ("runner.stdout", "实测"), ("runner.stderr", "err")):
                    (folder / name).write_text(text)
                expected.append(len(snippet) + len("实测") + (len("fullerr") if number == 1 else len("d")))
            rows = compare.review_material(compare.ROOT, run, len)
            self.assertEqual([row["focused"] for row in rows], expected)
            self.assertTrue(all(row["focused"] < row["selected"] for row in rows))

    def test_unknown_or_incomplete_result_layout_does_not_claim_savings(self):
        facts = dict(argv=["python3"], cwd="工作区", stdout="out", stderr="err",
                     timed_out=False, exit_code=1, candidate="a" * 40)
        raw = json.dumps(facts, indent=2, ensure_ascii=False) + "\n"
        for changed in (
            raw.replace('  "timed_out":', '    "timed_out":'),
            raw.replace('  "argv":', '  "future": 1,\n  "argv":'),
            raw.replace('  "cwd":', '  "cwd": "duplicate",\n  "cwd":'),
            raw.replace('  "timed_out":', '  "timed_out": true,\n  "timed_out":'),
            raw.replace('  "exit_code": 1', '  "exit_code": false'),
            raw.replace('  "exit_code": 1', '  "exit_code": 0'),  # Legacy success lacks completion facts.
            raw.replace('  "candidate":', '  "future": "unknown",\n  "candidate":'),
            raw.replace("a" * 40, "short"),
            raw.replace("\n", "\r\n"),
            raw.rstrip(),
        ):
            with self.subTest(raw=changed):
                self.assertIsNone(compare.focused_result(changed, json.loads(changed)))

    def test_malformed_native_brief_cannot_fall_back_to_disk(self):
        def broken(cwd, *args):
            self.assertIn("--brief", args)
            return "bad JSON"

        with self.assertRaises(json.JSONDecodeError):
            compare.native_task(Path("."), Path("run"), Path("base"), broken, [], brief=True)

    def test_native_handoff_count_excludes_deployment_path_and_jitter(self):
        def output(root, elapsed):
            program = root.resolve() / "work_agent" / "acceptance.py"
            return compare.native_handoff(f"{program}\nRan 2 tests in {elapsed}s\n2 failures", root)
        self.assertEqual(output(Path("long candidate directory"), 0.123), output(Path("base"), 12.345))
        self.assertIn("2 failures", output(Path("base"), 1))

    def test_claimed_inline_page_cannot_drop_files_or_retry_silently(self):
        def incomplete(cwd, tool, stage, *argv):
            self.assertEqual(stage, "collect")
            self.assertIn("--files", argv)
            return json.dumps(dict(head_sha=compare.CHANGE, merge_base_sha="base", base_sha="base",
                                   file_count=1, files=[], next_offset=0))

        with self.assertRaisesRegex(RuntimeError, "incomplete list"):
            compare.pr_task(Path("."), Path("run"), Path("baseline"), incomplete, [], inventory="collect")

    def test_batch_command_failure_is_not_treated_as_a_legacy_result(self):
        def broken_batch(cwd, tool, stage, *argv):
            if stage == "collect":
                return json.dumps(dict(head_sha=compare.CHANGE, merge_base_sha="base", base_sha="base",
                                       file_count=len(compare.FILES)))
            paths = [arg for arg in argv if str(arg).startswith("--path=")]
            if not paths:
                return json.dumps({"files": [dict(path=path, status="M", additions=1, deletions=0)
                                             for path in compare.FILES]})
            self.assertGreater(len(paths), 1, "retried an unsuccessful batch as individual files")
            raise RuntimeError("unavailable Git evidence")

        inventory = ["\n".join(prefix + path for path in compare.FILES) for prefix in ("M\t", "1\t0\t")]
        with patch.object(compare, "git", side_effect=inventory):
            with self.assertRaisesRegex(RuntimeError, "unavailable Git evidence"):
                compare.pr_task(Path("."), Path("run"), Path("baseline"), broken_batch, [])
