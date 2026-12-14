"""Real Git histories and offline REST doubles for the read-only skill."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from work_agent.storage import temporary, temporary_root

CODEX = Path(__file__).resolve().parents[1] / "codex"
sys.path.insert(0, str(CODEX / "tools"))
import pr_explain as pr
import pr_git
import tasklog
sys.path.pop(0)

URL = "https://github.com/acme/widget/pull/12"
IDENTITY = pr.parse_url(URL)


class MetadataTests(unittest.TestCase):
    def test_base_identity_is_required_when_supplied_but_head_can_be_a_fork(self):
        branch = {"ref": "feature", "sha": "a" * 40, "repo": {"full_name": "someone/widget"}}
        raw = {"number": 12, "title": "PR", "head": branch, "base": dict(branch, ref="main")}
        for extra in ({}, {"html_url": URL}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "base repository"):
                pr.metadata(IDENTITY, dict(raw, **extra))
        raw["base"]["repo"] = {"full_name": "Acme/Widget"}
        self.assertEqual(pr.metadata(IDENTITY, raw)["repository"], "acme/widget")

    def test_targets(self):
        self.assertEqual(pr.parse_url(URL + "/files?x=1#pos"), IDENTITY)
        for style in ("pull", "pulls", "merge_requests"):
            self.assertEqual(pr.parse_url(f"https://gitcode.com/a/b/{style}/108/")["number"], 108)
        for invalid in ("https://github.com.evil/a/b/pull/1", "https://github.com/a/b/pulls/1",
                        "https://github.com/a/../pull/1", "https://github.com/a/b/pull/0",
                        "https://github.com/a/b/pull/1/more", "https://u@github.com/a/b/pull/1",
                        "http://github.com/a/b/pull/1", "https://github.com/a/b/pull/1\n"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                pr.parse_url(invalid)

    def test_unauthorized_malformed_and_api_error(self):
        with patch.dict(os.environ, {"GH_TOKEN": "fixture-only"}), patch.object(pr, "build_opener") as opener:
            read = opener.return_value.open
            read.side_effect = HTTPError("http", 403, "forbidden", {}, None)
            with self.assertRaisesRegex(ValueError, "403"):
                pr.api(IDENTITY, "repos/acme/widget/pulls/12")
            read.side_effect = None
            read.return_value = io.BytesIO(b"not JSON")
            with self.assertRaises(ValueError):
                pr.api(IDENTITY, "repos/acme/widget/pulls/12")
            read.return_value = io.BytesIO(b'{"message":"bad credentials"}')
            with self.assertRaises(ValueError):
                pr.metadata(IDENTITY, pr.api(IDENTITY, "repos/acme/widget/pulls/12"))
        with self.assertRaises(ValueError):
            pr.metadata(dict(IDENTITY, number=1), {"number": True, "title": "x"})

    def test_gitcode_header_and_issue_scope(self):
        identity = pr.parse_url("https://gitcode.com/acme/widget/merge_requests/12")
        ref = {"ref": "feature", "sha": "a" * 40}
        payload = {"number": 12, "title": "PR", "head": ref, "base": ref, "body":
                   "#1 acme/lib#2 https://gitcode.com/a/b/issues/3 https://github.com/x/y/issues/4"}
        with patch.dict(os.environ, {"GITCODE_TOKEN": "fake-test-value"}), patch.object(pr, "build_opener") as op:
            op.return_value.open.return_value = io.BytesIO(json.dumps(payload).encode())
            data = pr.metadata(identity, pr.api(identity, "repos/acme/widget/pulls/12"))
            request = op.return_value.open.call_args[0][0]
            self.assertIsInstance(request, Request)
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, "https://api.gitcode.com/api/v5/repos/acme/widget/pulls/12")
            self.assertEqual(request.get_header("Authorization"), "Bearer fake-test-value")
            self.assertEqual(set(data["issues"]), {"acme/widget#1", "acme/lib#2", "a/b#3"})
        with patch.dict(os.environ, {"GITCODE_TOKEN": ""}), self.assertRaisesRegex(ValueError, "GITCODE_TOKEN"):
            pr.api(identity, "repos/acme/widget/pulls/12")

    def test_cli_http_error_not_silently_retried(self):
        bad = subprocess.CompletedProcess(["gh"], 1, b"{}", b"gh: denied (HTTP 403)")
        with (patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}),
              patch.object(pr.shutil, "which", return_value="/usr/bin/gh"),
              patch.object(pr.subprocess, "run", return_value=bad),
              patch.object(pr, "build_opener") as op,
              self.assertRaisesRegex(ValueError, "403")):
            pr.api(IDENTITY, "repos/acme/widget/pulls/12")
        op.assert_not_called()


class GitCases(unittest.TestCase):
    def setUp(self):
        tmp = temporary("PR fixture ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "Git source"
        self.run_dir = self.root / "task dir"
        self.meta = self.root / "API data.json"
        self.src.mkdir()
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.git("config", "commit.gpgsign", "false")
        (self.src / "old name").write_text("same\n")
        (self.src / "code.py").write_text("value = 0\n")
        self.ancestor = self.commit("initial")
        self.git("branch", "feature")
        (self.src / "main only").write_text("not in PR")
        self.base = self.commit("advance target")
        self.git("checkout", "-q", "feature")
        (self.src / "old name").rename(self.src / "new\tname\n")
        (self.src / "code.py").write_text("value = 1\n")
        (self.src / "-image").write_bytes(b"\0binary")
        self.head = self.commit("support value")
        self.payload = {"number": 12, "title": "sample", "body": "Fix #1 and acme/lib#2", "html_url": URL,
                        "base": {"ref": "main", "sha": self.base}, "head": {"ref": "feature", "sha": self.head}}
        self.meta.write_text(json.dumps(self.payload))

    def git(self, *args, data=None):
        return subprocess.check_output(["git", "-C", str(self.src), "-c", "core.hooksPath=" + os.devnull,
                                        *args], input=data).decode().strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def cli(self, *args, ok=True, env=None):
        proc = subprocess.run([sys.executable, "-B", "tools/pr_explain.py", *args, "--run", str(self.run_dir)],
                              cwd=CODEX, env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return json.loads(proc.stdout if ok else proc.stderr)

    def collect(self, *args, **kwargs):
        return self.cli("collect", URL, "--source", str(self.src), "--metadata", str(self.meta), *args, **kwargs)

    def logs(self):
        return [json.loads(row) for f in self.run_dir.glob("*.log") for row in f.read_text().splitlines()]

    def test_new_collect_allocates_temporary_cache(self):
        proc = subprocess.run([sys.executable, "-B", "tools/pr_explain.py", "collect", URL,
                               "--source", self.src, "--metadata", self.meta],
                              cwd=CODEX, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.run_dir = Path(json.loads(proc.stdout)["run"])
        self.assertEqual(self.run_dir.parent, temporary_root())
        self.assertRegex(self.run_dir.name, r"^pr-explain-\w+_\d{8}_\d{6}$")
        self.addCleanup(shutil.rmtree, self.run_dir)
        self.assertEqual(self.cli("status")["head_sha"], self.head)

    def test_merge_base_rename_binary_and_bounded_inspect(self):
        brief = self.collect()
        self.assertEqual(brief["merge_base_sha"], self.ancestor)
        self.assertEqual(brief["file_count"], 3)
        self.assertEqual(brief["commit_count"], 1)
        self.assertIn(f"/acme/widget/12/{self.head}", brief["report"])
        rows = self.cli("inspect")["files"]
        self.assertEqual([r["path"] for r in rows], ["-image", "code.py", "new\tname\n"])
        self.assertIsNone(rows[0]["additions"])
        self.assertEqual((rows[1]["additions"], rows[1]["deletions"]), (1, 1))
        self.assertEqual(rows[2]["old_path"], "old name")
        self.assertTrue(self.cli("inspect", "--path=-image")["binary"])
        self.assertIn("+value = 1", self.cli("inspect", "--path", "code.py")["diff"])
        self.assertEqual(self.cli("inspect", "--offset", "1", "--limit", "1")["files"], rows[1:2])
        self.cli("inspect", "--path", "not-changed", ok=False)
        self.cli("inspect", "--limit", "201", ok=False)
        self.assertEqual(self.cli("inspect", "--section", "body")["body"], self.payload["body"])

    def test_collect_file_preview_reuses_verified_inventory(self):
        for n in ("0", "201"):
            self.collect("--files", n, ok=False)
        self.assertFalse((self.run_dir / "summary.json").exists())
        first = self.collect("--files", "1")
        rows = self.cli("inspect", "--section", "files")["files"]
        self.assertEqual(first["file_count"], len(rows))
        self.assertEqual(first["files"], rows[:1])
        rest = self.cli("inspect", "--offset", str(first["next_offset"]))["files"]
        self.assertEqual(first["files"] + rest, rows)
        again = self.collect("--files", str(len(rows)))
        self.assertTrue(again["reused"])
        self.assertEqual(again["files"], rows)
        self.assertNotIn("next_offset", again)
        self.assertNotIn("files", self.collect())
        self.assertEqual(sum(row["stage"] == "diff" for row in self.logs()), 1)

    def test_selected_body_range_paginates_after_redaction(self):
        secret = "synthetic-boundary-credential"
        env = dict(os.environ, FIXTURE_TOKEN=secret)
        text = "界" * 11997 + secret + "🙂" * 14000
        self.payload["body"] = "first\r\n" + text + "\r\nlast"
        self.meta.write_text(json.dumps(self.payload))
        self.collect(env=env)
        args = ("inspect", "--section", "body", "--offset", "1", "--limit", "1")
        expected = text.replace(secret, "[REDACTED]")
        fingerprint = hashlib.sha256(expected.encode()).hexdigest()
        parts = []
        start = 0
        while True:
            page = self.cli(*args, "--char-offset", str(start), env=env)
            parts.append(page["body"])
            self.assertEqual((page["text_sha256"], page["char_offset"]), (fingerprint, start))
            self.assertLessEqual(len(page["body"]), 12000)
            self.assertNotIn(secret, page["body"])
            if not page["clipped"]:
                self.assertNotIn("next_char_offset", page)
                break
            self.assertEqual(page["next_char_offset"], start + 12000)
            self.assertLess(page["next_char_offset"], len(expected))
            start = page["next_char_offset"]
        self.assertEqual("".join(parts), expected)
        self.assertEqual(self.cli(*args, "--char-offset", str(len(expected)), env=env)["body"], "")
        self.cli(*args, "--char-offset", str(len(expected) + 1), ok=False, env=env)
        self.cli(*args, "--char-offset", "-1", ok=False, env=env)
        self.payload["body"] = self.payload["body"].replace(secret, "edited")
        self.meta.write_text(json.dumps(self.payload))
        self.assertTrue(self.collect(env=env)["reused"])
        self.assertNotEqual(self.cli(*args, env=env)["text_sha256"], fingerprint)
        self.payload["body"] = "first\n" + "x" * 12000 + "\nlast"
        self.meta.write_text(json.dumps(self.payload))
        self.assertTrue(self.collect()["reused"])
        exact = self.cli(*args)
        self.assertEqual(exact["body"], "x" * 12000)
        self.assertFalse(exact["clipped"])
        self.assertNotIn("text_sha256", exact)
        self.assertNotIn("next_char_offset", exact)

    def test_batch_diff_first_page_continues_single_text_path(self):
        secret = "synthetic-patch-credential"
        env = dict(os.environ, FIXTURE_TOKEN=secret)
        added = "界" * 11996 + secret + "Z" * 11993
        (self.src / "code.py").write_text(added + "\n")
        self.payload["head"]["sha"] = self.commit("long text line")
        self.meta.write_text(json.dumps(self.payload))
        self.collect(env=env)
        args = ("inspect", "--path", "code.py", "--offset", "6", "--limit", "1")
        first = self.cli(*args, "--path=-image", env=env)["patches"][0]
        second = self.cli(*args, "--char-offset", str(first["next_char_offset"]), env=env)
        expected = "+" + added.replace(secret, "[REDACTED]")
        self.assertEqual(len(expected), 24000)
        self.assertEqual(first["diff"] + second["diff"], expected)
        self.assertEqual(first["text_sha256"], hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(second["text_sha256"], first["text_sha256"])
        self.assertNotIn("next_char_offset", second)
        for flags in (("--path=-image",), ("--path", "code.py", "--path=-image"),
                      ("--section", "files"), ("--section", "commits"), ("--section", "issues")):
            self.cli("inspect", *flags, "--char-offset", "0", ok=False)

    def test_resume_metadata_refresh_no_second_diff_and_tamper_detection(self):
        self.assertFalse(self.collect()["reused"])
        self.payload["body"] = "edited #8"
        self.meta.write_text(json.dumps(self.payload))
        self.assertTrue(self.collect()["reused"])
        self.assertEqual(self.cli("status")["issues"], ["acme/widget#8"])
        self.assertEqual(sum(r["stage"] == "diff" for r in self.logs()), 1)
        path = self.run_dir / "summary.json"
        path.write_text(path.read_text().replace("sample", "rewritten"))
        self.cli("status", ok=False)
        self.assertEqual(self.logs()[-1]["status"], "error")
        self.assertFalse(self.collect()["reused"])
        self.assertEqual(self.cli("status")["title"], "sample")
        (self.run_dir / "state.json").unlink()
        self.assertFalse(self.collect()["reused"])
        self.assertEqual(self.cli("status")["head_sha"], self.head)

    def test_batch_matches_single_paths_atomically_and_logs_elapsed_time(self):
        self.collect()
        paths = ["new\tname\n", "code.py", "-image"]
        flags = ["--path=" + name for name in paths]
        expected = [dict(self.cli("inspect", flag), path=name) for name, flag in zip(paths, flags)]
        self.assertEqual(self.cli("inspect", *flags)["patches"], expected)
        progress = self.run_dir / "pr-explain.progress.json"
        outcome = json.loads(progress.read_text())
        self.assertEqual((outcome["status"], outcome["head"]), ("ok", self.head))
        self.assertEqual(outcome, self.logs()[-1])
        self.assertGreaterEqual(outcome["duration_ms"], 0)
        self.assertNotIn("+value = 1", progress.read_text())
        for bad in ([flags[0], "--path=missing"], [flags[1], flags[1]],
                    ["--path=" + str(i) for i in range(pr.MAX_PATHS + 1)]):
            error = self.cli("inspect", *bad, ok=False)
            self.assertNotIn("patches", error)
            self.assertGreaterEqual(self.logs()[-1]["duration_ms"], 0)
        self.assertEqual(json.loads(progress.read_text())["status"], "error")
        self.assertEqual(self.cli("status")["head_sha"], self.head)

    def test_inspect_requires_only_selected_binary_blobs(self):
        self.git("config", "gc.auto", "0")
        (self.src / "gone.bin").write_bytes(b"\0deleted")
        original = bytes(range(256)) * 8
        (self.src / "old.bin").write_bytes(original)
        base = self.commit("seed binary objects")
        self.git("branch", "-f", "main", base)
        (self.src / "gone.bin").unlink()
        (self.src / "old.bin").rename(self.src / "renamed.bin")
        (self.src / "renamed.bin").write_bytes(original + b"new tail")
        (self.src / "added.bin").write_bytes(b"\0added")
        (self.src / "code.py").write_text("value = 2\n")
        head = self.commit("add, delete and rename distinct binaries")
        self.payload["base"]["sha"], self.payload["head"]["sha"] = base, head
        self.meta.write_text(json.dumps(self.payload))
        self.collect()
        rows = {item["path"]: item for item in self.cli("inspect")["files"]}
        self.assertEqual([rows[p]["status"] for p in ("added.bin", "gone.bin", "renamed.bin")], ["A", "D", "R"])
        self.assertEqual(rows["renamed.bin"]["old_path"], "old.bin")

        for rev, side, selected in ((head, "added.bin", "added.bin"), (base, "gone.bin", "gone.bin"),
                                    (base, "old.bin", "renamed.bin"), (head, "renamed.bin", "renamed.bin")):
            with self.subTest(side=side):
                args = ("inspect", "--path", "code.py", "--path", selected)
                self.assertTrue(self.cli(*args)["patches"][1]["binary"])
                oid = self.git("rev-parse", f"{rev}:{side}")
                loose = self.src / ".git" / "objects" / oid[:2] / oid[2:]
                backup = self.root / oid
                loose.rename(backup)
                try:
                    self.assertIn("+value = 2", self.cli("inspect", "--path", "code.py")["diff"])
                    error = self.cli(*args, ok=False)
                    self.assertNotIn("patches", error)
                finally:
                    backup.rename(loose)

    def test_batch_verifies_every_commit_even_when_git_reports_success(self):
        blob = self.git("rev-parse", "HEAD:code.py")
        for wrong in ("b" * 40, blob):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "Git evidence"):
                pr_git.verify_objects(self.src, [self.head, wrong, self.ancestor], "commit")

    def test_issue_read_requires_explicit_reference_and_checks_remote_number(self):
        from argparse import Namespace
        self.collect()
        args = Namespace(command="issue", ref="other/repo#99")
        with patch.object(pr, "api") as remote:
            with self.assertRaises(ValueError):
                pr.inspect(args, self.run_dir)
            remote.assert_not_called()
            args.ref = "acme/lib#2"
            remote.return_value = {"number": 3, "title": "unrelated"}
            with self.assertRaises(ValueError):
                pr.inspect(args, self.run_dir)
            remote.return_value = {"number": 2, "title": "elsewhere",
                                   "repository_url": "https://api.github.com/repos/other/lib"}
            with self.assertRaisesRegex(ValueError, "repository mismatch"):
                pr.inspect(args, self.run_dir)
            remote.return_value = {"number": 2, "title": "title", "body": "body", "pull_request": {}}
            result = pr.inspect(args, self.run_dir)
            self.assertEqual(remote.call_args[0][1], "repos/acme/lib/issues/2")
            self.assertEqual(result["kind"], "pr")
            self.assertEqual(json.loads(Path(result["issue"]).read_text())["body"], "body")

    def test_failure_does_not_publish_or_replace_a_valid_snapshot(self):
        for bad in ({"message": "forbidden"}, dict(self.payload, html_url=URL.replace("acme", "other")),
                    dict(self.payload, head=dict(self.payload["head"], sha=self.base))):
            self.meta.write_text(json.dumps(bad))
            self.collect(ok=False)
            self.assertFalse((self.run_dir / "summary.json").exists())
        self.meta.write_text(json.dumps(self.payload))
        original = self.collect()
        (self.src / "new").write_text("changed")
        self.commit("move branch")
        self.collect(ok=False)
        self.assertEqual(self.cli("status")["head_sha"], original["head_sha"])

    def test_log_redaction(self):
        secret = "unusual-cached-value"
        self.meta.write_text(json.dumps(dict(self.payload, title=secret, body="ghp_" + "Q" * 30)))
        brief = self.collect(env=dict(os.environ, SERVICE_TOKEN=secret))
        self.assertNotIn(secret, json.dumps(brief))
        for path in self.run_dir.iterdir():
            if path.is_file():
                self.assertNotIn(secret, path.read_text())
                self.assertNotIn("Q" * 30, path.read_text())
        self.assertTrue(all(row["timestamp"] and row["stage"] and row["status"] for row in self.logs()))
        self.assertNotIn("Basic tools", tasklog.redact("Authorization: Basic tools"))
        self.assertEqual(tasklog.redact("Basic tools"), "Basic tools")

    def test_more_than_250_commits_with_shallow_deepening(self):
        # Simulate a provider's PR ref via a local file URL. No credential or network is needed.
        lines = []
        for i in range(260):
            parent = "from " + self.head + "\n" if i == 0 else ""
            lines.append(f"commit refs/pull/12/head\ncommitter Test <t@example.test> 1700000000 +0000\n"
                         f"data 1\nx\n{parent}\n")
        self.git("fast-import", "--quiet", data="".join(lines).encode())
        self.payload["head"]["sha"] = self.git("rev-parse", "refs/pull/12/head")
        self.run_dir.mkdir()
        original = pr_git.git

        def local(repo, *args, **kwargs):
            if args[0] == "fetch":
                args = [self.src.as_uri() if s == "https://github.com/acme/widget.git" else s for s in args]
                self.assertIn(self.src.as_uri(), args)
            return original(repo, *args, **kwargs)

        with patch.object(pr_git, "git", side_effect=local):
            result = pr_git.evidence(self.run_dir, self.run_dir / "repo.git",
                                     pr.metadata(IDENTITY, self.payload), local=False)
        self.assertEqual(len(result["commits"]), 261)
        self.assertEqual(result["merge_base_sha"], self.ancestor)
        self.assertEqual([r["depth"] for r in self.logs() if r["status"] == "ok"], ["--depth=32", "--deepen=468"])


if __name__ == "__main__":
    unittest.main()
