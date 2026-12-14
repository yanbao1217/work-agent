"""Keep the historical benchmark honest when both sides have the same capabilities."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from work_agent.storage import temporary

from testing import compare_tasks as compare


class TaskComparison(unittest.TestCase):
    def test_clean_head_compared_to_itself(self):
        history = subprocess.run(["git", "cat-file", "-e", compare.CHANGE + "^{commit}"], cwd=compare.ROOT,
                                 capture_output=True)
        if history.returncode:
            self.skipTest("benchmark needs the fixed Git change in local history")
        with temporary("compare-") as temp:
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
        a, b = (rows["pr_task"][side][0] for side in ("before", "after"))
        for key in ("method", "outcome", "python_calls", "handoff", "inventory"):
            self.assertEqual(a[key], b[key], key)
        calls = (1 if a["inventory"] == "collect" else 2) + (1 if a["method"] == "batch" else len(compare.FILES))
        self.assertEqual(a["python_calls"], calls)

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


if __name__ == "__main__":
    unittest.main()
