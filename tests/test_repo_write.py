"""Exercise the CLI with a local gh double. No remote requests are made."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from work_agent.storage import temporary

CODEX = Path(__file__).resolve().parents[1] / "codex"
MOCK = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
assert os.environ["GH_HOST"] == "github.com"
file = Path(os.environ["MOCK_GITHUB"])
data = json.loads(file.read_text())
with file.with_suffix(".calls").open("a") as calls:
    print(json.dumps(args), file=calls)

def flag(key):
    if key == "--body" and "--body-file" in args:
        assert flag("--body-file") == "-"
        return sys.stdin.buffer.read().decode()
    return args[args.index(key) + 1]

def reply(value):
    print(json.dumps(value))
    sys.exit(0)

if data.get("unauthorized"):
    sys.exit("HTTP 401 Bad credentials")
if args[:2] == ["repo", "view"]:
    reply({"nameWithOwner": "acme/widget"})
if args[:2] == ["api", "user"]:
    reply({"login": "octo"})
if args[0] == "api":
    if "/labels/" in args[1]:
        reply({"name": args[1].rsplit("/", 1)[1]})
    if "/issues/comments/" in args[1]:
        reply(data["comment"])
    if "/comments?" in args[1]:
        reply([])
if args[1] == "view":
    fields = flag("--json").split(",")
    obj = data["readback"] if data["writes"] and "readback" in data else data["object"]
    reply({k: obj[k] for k in fields if k in obj})
if args[1] == "list":
    reply([])
valid = {("issue", "create"), ("pr", "edit"), ("pr", "comment"), ("issue", "close"),
         ("issue", "reopen"), ("pr", "ready"), ("issue", "edit")}
assert tuple(args[:2]) in valid, args
if "MOCK_CHECKPOINT" in os.environ:
    import hashlib
    run = Path(os.environ["MOCK_CHECKPOINT"])
    state = json.loads((run / "state.json").read_text())
    proof = json.loads((run / "write-proof.json").read_text())
    encoded = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert state["status"] == proof["status"] == "executing"
    assert hashlib.sha256(encoded).hexdigest() == proof["state_sha256"]
    assert state["digest"] == proof["preview_digest"]
    data["observed_proof"] = proof["preview_digest"]
target = data["object"]
url = "https://github.com/acme/widget/" + ("pull/" if args[0] == "pr" else "issues/") + str(target["number"])
if args[1] == "comment":
    url += "#issuecomment-432"
    data["comment"] = {"id": 432, "user": {"login": data.get("author", "octo")}, "body": flag("--body"), "html_url": url}
elif args[1] == "ready":
    target["isDraft"] = False
elif args[1] in ("close", "reopen"):
    target["state"] = "OPEN" if args[1] == "reopen" else "CLOSED"
    target["stateReason"] = flag("--reason").upper().replace(" ", "_") if "--reason" in args else None
else:
    for option, field in [("--title","title"),("--body","body"),("--base","baseRefName")]:
        if option in args or option == "--body" and "--body-file" in args:
            target[field] = flag(option)
    if "--label" in args:
        target["labels"] = [{"name": flag("--label")}]
    if "--assignee" in args:
        target["assignees"] = [{"login": "octo" if flag("--assignee") == "@me" else flag("--assignee")}]
    if "--add-label" in args:
        target["labels"].append({"name":flag("--add-label")})
    if "--remove-label" in args:
        target["labels"] = [item for item in target["labels"] if item["name"] != flag("--remove-label")]
data["writes"] += 1
file.write_text(json.dumps(data))
if data.get("disconnect"):
    sys.exit("connection interrupted")
if data.get("wrong_url"):
    url = url.replace("acme/widget", "someone/else")
print(url)
'''


class RepoWrite(unittest.TestCase):
    def setUp(self):
        tmp = temporary("write fixture ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "db.json"
        self.run_dir = self.root / "run with spaces"
        self.request = self.root / "request input.json"
        executable = self.root / "gh"
        executable.write_text(MOCK)
        executable.chmod(0o755)
        self.put({"object": {"number": 12, "title": "before", "body": "", "headRefOid": "a" * 40,
                             "labels": [], "state": "OPEN", "stateReason": None, "isDraft": True}, "writes": 0})
        self.env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"], MOCK_GITHUB=str(self.db),
                        GH_HOST="elsewhere.invalid", PYTHONDONTWRITEBYTECODE="1")

    def get(self):
        return json.loads(self.db.read_text())

    def put(self, data):
        self.db.write_text(json.dumps(data))

    def cli(self, stage, *args, success=True):
        proc = subprocess.run([sys.executable, "tools/repo_write.py", stage, "--run", str(self.run_dir), *args],
                              env=self.env, cwd=CODEX, text=True, capture_output=True)
        self.assertEqual(proc.returncode == 0, success, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def prepare(self, operation, **kwargs):
        self.request.write_text(json.dumps(dict(repository="acme/widget", operation=operation, **kwargs)))
        return self.cli("prepare", "--request", str(self.request))

    def test_new_preview_persists_evidence_without_the_draft(self):
        self.env["HOME"] = str(self.root)
        self.request.write_text(json.dumps(dict(repository="acme/widget", operation="edit-pr-meta",
                                                number=12, title="after")))
        proc = subprocess.run([sys.executable, "-B", "tools/repo_write.py", "prepare", "--request", self.request],
                              env=self.env, cwd=CODEX, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        preview = json.loads(proc.stdout)
        self.run_dir = Path(preview["run"])
        self.assertEqual(self.run_dir.parent, self.root / ".work-agent/writes")
        self.request.unlink()
        self.assertEqual(self.get()["writes"], 0)
        self.assertEqual(self.cli("status")["digest"], preview["digest"])
        self.cli("apply", "--confirm", preview["digest"])
        self.assertEqual(self.cli("status")["status"], "verified")
        self.assertEqual(self.get()["writes"], 1)

    def test_edit_preview_race_and_confirmation(self):
        title = '--flag "$()" \n 中文'
        preview = self.prepare("edit-pr-meta", number=12, title=title)
        self.assertEqual(preview["before"]["title"], "before")
        self.assertEqual(preview["command"][-1], title)
        self.cli("apply", "--confirm", preview["digest"][:10], success=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.cli("apply", "--confirm", preview["digest"]), range(2)))
        self.assertEqual([o["status"] for o in results], ["verified", "verified"])
        self.assertEqual(self.get()["writes"], 1)
        self.assertEqual(self.get()["object"]["title"], title)

    def test_restored_prepared_state_never_reissues_a_write(self):
        for index, (op, fields, disconnect) in enumerate((
            ("comment", {"kind": "pr", "number": 12, "body": "once"}, False),
            ("create-issue", {"title": "fixture issue"}, True),
            ("edit-pr-meta", {"number": 12, "title": "new title"}, False),
        )):
            with self.subTest(op=op):
                self.run_dir = self.root / f"restore {index}"
                self.put(dict(self.get(), disconnect=disconnect))
                preview = self.prepare(op, **fields)
                state_path = self.run_dir / "state.json"
                prepared = state_path.read_bytes()
                self.cli("apply", "--confirm", preview["digest"], success=not disconnect)
                calls = self.db.with_suffix(".calls")
                before = calls.read_bytes()
                proof = self.run_dir / "write-proof.json"
                saved_proof = proof.read_bytes()
                state_path.write_bytes(prepared)
                for stage, options in (("prepare", ("--request", str(self.request))),
                                       ("apply", ("--confirm", preview["digest"])), ("status", ())):
                    error = self.cli(stage, *options, success=False)
                    self.assertIn("inspect", error["error"])
                    self.assertEqual(state_path.read_bytes(), prepared)
                    self.assertEqual(proof.read_bytes(), saved_proof)
                self.assertEqual(self.get()["writes"], index + 1)
                self.assertEqual(calls.read_bytes(), before)

    def test_cached_verified_requires_its_original_receipt_and_readback(self):
        preview = self.prepare("comment", kind="pr", number=12, body="do not log this fixture")
        self.cli("apply", "--confirm", preview["digest"])
        state_path = self.run_dir / "state.json"
        original = state_path.read_bytes()
        calls = self.db.with_suffix(".calls")
        before = calls.read_bytes()
        proof = self.run_dir / "write-proof.json"
        self.assertNotIn("do not log this fixture", proof.read_text())
        self.assertEqual(self.cli("status")["verified"]["id"], 432)
        self.assertEqual(self.cli("apply", "--confirm", preview["digest"])["status"], "verified")
        for field, wrong in (("id", 433), ("author", "other"), ("url", "https://example.invalid/replacement")):
            with self.subTest(field=field):
                changed = json.loads(original)
                changed["verified"][field] = wrong
                state_path.write_text(json.dumps(changed))
                self.cli("status", success=False)
        state_path.write_text(json.dumps({"digest": preview["digest"], "status": "verified"}))
        self.cli("apply", "--confirm", preview["digest"], success=False)
        state_path.write_bytes(original)
        proof.unlink()  # Legacy runs and an accidentally lost witness both require manual review.
        self.cli("status", success=False)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertEqual(calls.read_bytes(), before)
        self.assertEqual(self.get()["writes"], 1)

    def test_independent_record_is_durable_before_dispatch(self):
        # Have the gh double observe both pre-dispatch files at the actual mutation boundary.
        self.env["MOCK_CHECKPOINT"] = str(self.run_dir)
        preview = self.prepare("create-issue", title="checkpoint")
        self.cli("apply", "--confirm", preview["digest"])
        self.assertEqual(self.get()["observed_proof"], preview["digest"])

    def test_confirmation_applies_to_one_preview_only(self):
        first = self.prepare("comment", kind="pr", number=12, body="same")
        self.run_dir = self.root / "another run"
        second = self.prepare("comment", kind="pr", number=12, body="same")
        self.assertNotEqual(second["digest"], first["digest"])
        self.cli("apply", "--confirm", first["digest"], success=False)
        self.assertEqual(self.get()["writes"], 0)

    def test_stale_head_cannot_dispatch(self):
        preview = self.prepare("edit-pr-meta", number=12, body="change")
        db = self.get()
        db["object"]["headRefOid"] = "b" * 40
        self.put(db)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertEqual(self.cli("status")["status"], "stale")
        self.assertEqual(self.get()["writes"], 0)

    def test_create_and_verify_requested_labels_assignees(self):
        preview = self.prepare("create-issue", title="abc", labels=["bug"], assignees=["@me"])
        receipt = self.cli("apply", "--confirm", preview["digest"])
        self.assertEqual(receipt["verified"]["url"], "https://github.com/acme/widget/issues/12")
        self.assertEqual(receipt["verified"]["fields"]["assignees"], ["octo"])

    def test_existing_label_and_close_reason(self):
        preview = self.prepare("label", kind="issue", number=12, label="bug", action="add")
        self.cli("apply", "--confirm", preview["digest"])
        self.run_dir = self.root / "close"
        preview = self.prepare("issue-state", number=12, action="close", reason="not planned")
        changed = self.cli("apply", "--confirm", preview["digest"])
        self.assertEqual(changed["verified"]["fields"]["stateReason"], "NOT_PLANNED")

    def test_comment_author_mismatch_can_be_rechecked(self):
        self.put(dict(self.get(), author="other"))
        preview = self.prepare("comment", kind="pr", number=12, body="line1\nline2")
        receipt = self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertEqual(receipt["status"], "unverified")
        db = self.get()
        db["comment"]["user"]["login"] = "octo"
        self.put(db)
        self.assertEqual(self.cli("status")["verified"]["id"], 432)
        self.assertEqual(self.get()["writes"], 1)

    def test_pr_comment_readback_requires_confirmed_head(self):
        original = self.get()["object"]["headRefOid"]
        self.put(dict(self.get(), readback={"number": 12, "headRefOid": "b" * 40}))
        preview = self.prepare("comment", kind="pr", number=12, body="one")
        self.assertEqual(self.cli("apply", "--confirm", preview["digest"], success=False)["status"], "unverified")
        self.put(dict(self.get(), readback={"number": 12}))
        self.assertEqual(self.cli("status")["status"], "unverified")
        self.put(dict(self.get(), readback={"number": 12, "headRefOid": original}))
        self.assertEqual(self.cli("status")["verified"]["id"], 432)
        self.assertEqual(self.get()["writes"], 1)

    def test_disconnect_without_receipt_stays_unverified(self):
        self.put(dict(self.get(), disconnect=True))
        preview = self.prepare("comment", kind="pr", number=12, body="one")
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        calls = self.db.with_suffix(".calls")
        initial = calls.read_bytes()
        for _ in range(2):
            state = self.cli("status")
            self.assertEqual(state["status"], "unverified")
            self.assertEqual(state["manual_check_url"], "https://github.com/acme/widget/pull/12")
        self.assertEqual(calls.read_bytes(), initial)
        self.assertEqual(self.get()["writes"], 1)

    def test_lost_issue_receipt_requires_manual_check_and_has_compact_progress(self):
        self.put(dict(self.get(), disconnect=True))
        preview = self.prepare("create-issue", title="private title")
        progress = self.run_dir / "repo-write.progress.json"
        self.assertEqual(json.loads(progress.read_text())["digest"], preview["digest"])
        self.assertNotIn("private title", progress.read_text())
        self.cli("apply", "--confirm", "wrong", success=False)
        self.assertEqual(json.loads(progress.read_text())["status"], "error")
        self.assertGreaterEqual(json.loads(progress.read_text())["duration_ms"], 0)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        calls = self.db.with_suffix(".calls").read_bytes()
        result = self.cli("status")
        self.assertEqual(result["manual_check_url"], "https://github.com/acme/widget/issues")
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(calls, self.db.with_suffix(".calls").read_bytes())
        log = next(self.run_dir.glob("repo-write_*.log"))
        self.assertEqual(json.loads(log.read_text().splitlines()[-1]), json.loads(progress.read_text()))
        self.assertEqual(self.get()["writes"], 1)

    def test_wrong_repo_in_receipt_cannot_verify(self):
        self.put(dict(self.get(), wrong_url=True))
        preview = self.prepare("comment", kind="pr", number=12, body="one")
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertEqual(self.cli("status")["status"], "unverified")

    def test_lost_write_state_cannot_create_a_new_attempt(self):
        preview = self.prepare("comment", kind="pr", number=12, body="single comment")
        self.assertEqual(self.cli("apply", "--confirm", preview["digest"])["status"], "verified")
        (self.run_dir / "state.json").unlink()
        calls_before = self.db.with_suffix(".calls").read_bytes()
        self.cli("prepare", "--request", str(self.request), success=False)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertFalse((self.run_dir / "state.json").exists())
        self.assertEqual(self.db.with_suffix(".calls").read_bytes(), calls_before)
        self.assertEqual(self.get()["writes"], 1)

    def test_body_transport_preserves_argument_boundaries_and_log_privacy(self):
        # 1024 UTF-8 bytes is inclusive, even with a newline and shell metacharacters.
        line = 'private-line-marker\n--delete-branch "`$HOME`" 例\n'
        inline = line + "x" * (1024 - len(line.encode("utf-8")))
        cases = [(inline, ["--body", inline]),
                 (inline + "x", ["--body-file", "-"]),
                 ("private-line-marker" + "例" * 350, ["--body-file", "-"])]
        for index, (body, body_args) in enumerate(cases):
            with self.subTest(index=index):
                self.run_dir = self.root / f"body transport {index}"
                preview = self.prepare("comment", kind="pr", number=12, body=body)
                self.assertEqual(preview["request"]["body"], body)
                expected = ["gh", "pr", "comment", "12", "-R", "acme/widget", *body_args]
                self.assertEqual(preview["command"], expected)
                self.assertEqual(self.cli("apply", "--confirm", preview["digest"])["status"], "verified")
                self.assertEqual(self.get()["comment"]["body"], body)
                calls = [json.loads(line) for line in self.db.with_suffix(".calls").read_text().splitlines()]
                self.assertEqual([argv for argv in calls if argv[:2] == ["pr", "comment"]][-1], expected[1:])
                logs = [line for log in self.run_dir.glob("*.log") for line in log.read_text().splitlines()]
                self.assertTrue(any(json.loads(line)["stage"] == "dispatch" for line in logs))
                self.assertFalse(any("private-line-marker" in line for line in logs))

    def test_saved_preview_edits_invalidate_its_confirmation(self):
        preview = self.prepare("comment", kind="pr", number=12, body="original")
        path = self.run_dir / "preview.json"
        original = path.read_bytes()
        calls_before = self.db.with_suffix(".calls").read_bytes()
        for field in ("command", "request", "before"):
            with self.subTest(field=field):
                changed = json.loads(original)
                if field == "command":
                    changed[field][-1] = "different"
                else:
                    changed[field]["body"] = "different"
                path.write_text(json.dumps(changed))
                self.cli("apply", "--confirm", preview["digest"], success=False)
                self.assertEqual(self.get()["writes"], 0)
                self.assertEqual(self.db.with_suffix(".calls").read_bytes(), calls_before)

    def test_edited_field_drift_invalidates_preview_even_with_same_head(self):
        preview = self.prepare("edit-pr-meta", number=12, title="requested title", body="requested body")
        db = self.get()
        db["object"]["body"] = "another editor's change"
        self.put(db)
        self.cli("apply", "--confirm", preview["digest"], success=False)
        self.assertEqual(self.cli("status")["status"], "stale")
        self.assertEqual(self.get()["writes"], 0)
        self.assertEqual(self.get()["object"]["body"], "another editor's change")

    def test_wrong_missing_or_misaddressed_readback_stays_unverified(self):
        head = self.get()["object"]["headRefOid"]
        expected = {"number": 12, "title": "new title", "headRefOid": head}
        self.put(dict(self.get(), readback=dict(expected, title="wrong title")))
        preview = self.prepare("edit-pr-meta", number=12, title="new title")
        self.assertEqual(self.cli("apply", "--confirm", preview["digest"], success=False)["status"], "unverified")
        for response in ({"number": 12, "headRefOid": head}, dict(expected, number=13),
                         {"number": 12, "title": "new title"}, dict(expected, headRefOid="b" * 40)):
            with self.subTest(readback=response):
                self.put(dict(self.get(), readback=response))
                self.assertEqual(self.cli("status")["status"], "unverified")
        self.put(dict(self.get(), readback=expected))
        self.assertEqual(self.cli("status")["status"], "verified")
        self.assertEqual(self.get()["writes"], 1)

    def test_out_of_scope_operations_stop_before_gh(self):
        original = dict(repository="acme/widget", operation="pr-state", action="close", number=12)
        for edits in ({"operation": "merge"}, {"action": "ready", "deleteBranch": True},
                      {"repository": "example.org/acme/widget"}, {"number": [12, 13]},
                      {"number": True}, {"kind": "pr", "operation": "label", "action": "add", "label": "a,b"}):
            with self.subTest(edits=edits):
                self.request.write_text(json.dumps(dict(original, **edits)))
                self.cli("prepare", "--request", str(self.request), success=False)
        self.assertFalse(self.db.with_suffix(".calls").exists())
        self.assertFalse((self.run_dir / "preview.json").exists())

    def test_reject_secret_invalid_json_and_failed_auth(self):
        secret = "mock-secret-super-private"
        self.env["EXAMPLE_TOKEN"] = secret
        for content in (json.dumps(dict(repository="acme/widget", operation="create-issue", title=secret)),
                        '{"repository":"acme/widget","operation":"close","operation":"merge"}'):
            self.request.write_text(content)
            self.cli("prepare", "--request", str(self.request), success=False)
        self.put(dict(self.get(), unauthorized=True))
        self.request.write_text(json.dumps(dict(repository="acme/widget", operation="create-issue", title="task")))
        error = self.cli("prepare", "--request", str(self.request), success=False)
        self.assertIn("401", error["error"])
        self.assertEqual(self.get()["writes"], 0)
        files = list(self.run_dir.glob("*.log"))
        self.assertTrue(files)
        self.assertTrue(all(secret not in f.read_text() for f in self.run_dir.iterdir()))


if __name__ == "__main__":
    unittest.main()
