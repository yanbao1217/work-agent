"""Prepare, apply once, and independently read back a scoped GitHub operation."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import quote

from tasklog import clean, event, locked, redact, run_path, write_json


FIELDS = {
    "create-issue": {"title", "body", "labels", "assignees"},
    "comment": {"kind", "number", "body"},
    "edit-pr-meta": {"number", "title", "body", "base"},
    "pr-state": {"number", "action"},
    "issue-state": {"number", "action", "reason"},
    "label": {"kind", "number", "action", "label"},
}
ROLLBACK = {
    "create-issue": "可另行确认关闭 Issue；已分配的编号和通知保留。",
    "comment": "作者可在 GitHub 手动删除评论；本工具仅支持新增评论。",
    "edit-pr-meta": "可另行确认将变更字段恢复为 before 中的值。",
    "pr-state": "关闭和重开可另行确认逆操作；转为待审后，本工具不能恢复草稿。",
    "issue-state": "可另行确认关闭或重开；原关闭原因保存在 before 中。",
    "label": "可另行确认恢复 before 中的标签成员关系。",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    def unique(items):
        result = dict(items)
        require(len(result) == len(items), "duplicate JSON key")
        return result
    obj = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(isinstance(obj, dict), "expected a JSON object")
    return obj


def validate(r):
    require(isinstance(r, dict), "request must be a JSON object")
    op = r.get("operation")
    require(isinstance(op, str) and op in FIELDS, "unsupported operation")
    require(not set(r) - FIELDS[op] - {"repository", "operation"}, "unknown request field")
    repo = r.get("repository")
    require(isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo)
            and repo.split("/")[1] not in {".", ".."}, "expected GitHub.com owner/repository")
    if op != "create-issue":
        require(type(r.get("number")) is int and r["number"] > 0, "positive object number required")
    if op in {"label", "comment"}:
        require(r.get("kind") in ("issue", "pr"), "kind must be issue or pr")
    required_text = {"create-issue": ["title"], "comment": ["body"], "label": ["label"]}.get(op, [])
    for key in set(required_text) | (set(r) & {"title", "body", "base", "label"}):
        value = r.get(key)
        require(isinstance(value, str) and "\x00" not in value, f"invalid {key}")
        if key != "body" or op == "comment":
            require(value.strip(), f"empty {key}")
    if op == "edit-pr-meta":
        require(set(r) & {"title", "body", "base"}, "no PR metadata requested")
    actions = {"pr-state": ("close", "reopen", "ready"), "issue-state": ("close", "reopen"),
               "label": ("add", "remove")}
    if op in actions:
        require(r.get("action") in actions[op], "unsupported action")
    if "reason" in r:
        require(r["action"] == "close" and r["reason"] in ("completed", "not planned"), "invalid close reason")
    for key in ("labels", "assignees"):
        if key in r:
            values = r[key]
            require(isinstance(values, list) and all(isinstance(v, str) and v.strip() and "\0" not in v
                    for v in values), f"invalid {key}")
            require(len(set(v.casefold() for v in values)) == len(values), f"duplicate {key}")
    # gh parses repeated --label/--assignee values as CSV. Reject ambiguous encodings.
    names = r.get("labels", []) + r.get("assignees", []) + ([r["label"]] if op == "label" else [])
    require(all(not re.search('[,"\r\n]', item) for item in names), "ambiguous label/assignee argument")
    require(clean(r) == r, "request contains a credential")
    return r


def kind_of(r):
    if r["operation"] in ("edit-pr-meta", "pr-state"):
        return "pr"
    return r.get("kind", "issue")


def gh(*args, body=None):
    env = dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_PAGER="cat", NO_COLOR="1")
    env.pop("GH_DEBUG", None)
    try:
        result = subprocess.run(["gh", *args], env=env, input=(body or "").encode(), capture_output=True,
                                timeout=45)
    except subprocess.TimeoutExpired:
        raise ValueError("gh timed out; check status before proceeding") from None
    if result.returncode:
        status = re.search(rb"HTTP (\d{3})", result.stderr)
        code = status[0].decode() if status else "check GitHub permissions, input or network"
        raise ValueError(f"gh exited {result.returncode}: {code}")
    return result.stdout.decode().strip()


def query(*args):
    data = json.loads(gh(*args))
    require(isinstance(data, dict), "expected a GitHub object")
    return data


def body_args(body):
    # Keep short literal text in one argument; gh reads longer bodies from stdin.
    if len(body.encode("utf-8")) > 1024:
        return ["--body-file", "-"]
    return ["--body", body]


def command(r):
    op, repo = r["operation"], r["repository"]
    if op == "create-issue":
        argv = ["gh", "issue", "create", "-R", repo, "--title", r["title"], *body_args(r.get("body", ""))]
        for field, flag in (("labels", "--label"), ("assignees", "--assignee")):
            for item in r.get(field, []):
                argv.extend([flag, item])
        return argv
    verb = "comment" if op == "comment" else r["action"] if op.endswith("-state") else "edit"
    argv = ["gh", kind_of(r), verb, str(r["number"]), "-R", repo]
    if op == "label":
        argv += ["--" + r["action"] + "-label", r["label"]]
    for key in ("title", "body", "base", "reason"):
        if key in r:
            argv += body_args(r[key]) if key == "body" else ["--" + key, r[key]]
    return argv


def named_items(value, key):
    require(isinstance(value, list) and all(isinstance(obj, dict) and isinstance(obj.get(key), str)
            for obj in value), "invalid GitHub label/assignee list")
    return sorted(obj[key] for obj in value)


def view(r, number, fields):
    keys = list(dict.fromkeys(["number", *fields]))
    obj = query(kind_of(r), "view", str(number), "-R", r["repository"], "--json", ",".join(keys))
    require(type(obj.get("number")) is int and obj["number"] == number, "GitHub object number mismatched")
    result = {}
    for key in fields:
        require(key in obj, f"GitHub response missing {key}")
        value = obj[key]
        if key in ("labels", "assignees"):
            value = named_items(value, "name" if key == "labels" else "login")
        elif key == "isDraft":
            require(type(value) is bool, "invalid draft state")
        elif key == "stateReason":
            require(value is None or isinstance(value, str), "invalid state reason")
        else:
            require(isinstance(value, str) and (value or key == "body"), f"invalid GitHub field {key}")
        result[key] = value
    return result


def make_preview(r, preparing=True):
    op, repo = r["operation"], r["repository"]
    identity = query("repo", "view", repo, "--json", "nameWithOwner")
    require(str(identity.get("nameWithOwner", "")).casefold() == repo.casefold(), "repository mismatch")
    before, expected = {}, {}
    if op in ("create-issue", "comment"):
        actor = query("api", "user").get("login")
        require(isinstance(actor, str) and actor.strip(), "authenticated account unavailable")
        before["actor"] = actor
    labels = r.get("labels", []) + ([r["label"]] if op == "label" else [])
    for label in labels:
        value = query("api", f"repos/{repo}/labels/{quote(label, safe='')}")
        require(value.get("name") == label, "existing label name mismatch")

    if op == "create-issue":
        expected.update(title=r["title"], body=r.get("body", ""))
        for field in ("labels", "assignees"):
            if field in r:
                expected[field] = sorted(before["actor"] if field == "assignees" and v == "@me" else v
                                         for v in r[field])
    elif op == "edit-pr-meta":
        expected = {"baseRefName" if k == "base" else k: r[k] for k in ("title", "body", "base") if k in r}
    elif op.endswith("-state"):
        action = r["action"]
        if action == "ready":
            expected["isDraft"] = False
        else:
            expected["state"] = "OPEN" if action == "reopen" else "CLOSED"
        if "reason" in r:
            expected["stateReason"] = r["reason"].replace(" ", "_").upper()

    if op != "create-issue":
        fields = list(expected)
        if op == "label":
            fields.append("labels")
        if kind_of(r) == "pr":
            fields.append("headRefOid")
        if op == "issue-state" and "stateReason" not in fields:
            fields.append("stateReason")
        before.update(view(r, r["number"], fields))
        if op == "label":
            current = set(before["labels"])
            new = current | {r["label"]} if r["action"] == "add" else current - {r["label"]}
            expected["labels"] = sorted(new)
        if preparing and expected:
            require(any(before[k] != v for k, v in expected.items()), "object already has requested values")
    return {"request": r, "command": command(r), "before": before, "expected": expected, "rollback": ROLLBACK[op]}


def digest(preview):
    raw = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def receipt_number(r, url):
    part = "pull" if kind_of(r) == "pr" else "issues"
    pattern = rf"https://github\.com/{re.escape(r['repository'])}/{part}/([1-9][0-9]*)"
    if r["operation"] == "comment":
        pattern += r"#issuecomment-([1-9][0-9]*)"
    match = re.fullmatch(pattern, url, re.IGNORECASE)
    require(match is not None, "missing or mismatched GitHub receipt URL")
    number = int(match[1])
    require(r.get("number", number) == number, "receipt number mismatch")
    return number, int(match[2]) if match.lastindex == 2 else None


def target_url(r):
    repo = f"https://github.com/{r['repository']}"
    if r["operation"] == "create-issue":
        return repo + "/issues"
    return f"{repo}/{'pull' if kind_of(r) == 'pr' else 'issues'}/{r['number']}"


def verify(preview, state):
    r, expected = preview["request"], preview["expected"]
    op = r["operation"]
    repo = r["repository"]
    if op in ("create-issue", "comment"):
        url = state.get("receipt")
        require(url, "no unique write receipt; inspect GitHub manually, do not resend")
        number, comment_id = receipt_number(r, url)
        if op == "comment":
            obj = query("api", f"repos/{repo}/issues/comments/{comment_id}")
            require(obj.get("id") == comment_id and obj.get("body") == r["body"]
                    and isinstance(obj.get("user"), dict)
                    and obj["user"].get("login") == preview["before"]["actor"], "comment ID, author or body mismatch")
            issue_url = f"https://api.github.com/repos/{repo}/issues/{number}"
            links = [("issue_url", issue_url), ("html_url", url)]
            require(any(k in obj for k, _ in links) and all(
                isinstance(obj[k], str) and obj[k].casefold() == target.casefold()
                for k, target in links if k in obj), "comment target mismatch")
            if kind_of(r) == "pr":
                ref = view(r, number, ["headRefOid"])
                require(ref["headRefOid"] == preview["before"]["headRefOid"], "PR head changed during write")
            return {"url": url, "id": comment_id, "author": obj["user"]["login"]}
    else:
        number = r["number"]
        url = target_url(r)
    fields = list(expected)
    if "headRefOid" in preview["before"]:
        fields.append("headRefOid")
    actual = view(r, number, fields)
    if "headRefOid" in actual:
        require(actual.pop("headRefOid") == preview["before"]["headRefOid"], "PR head changed during write")
    require(actual == expected, "readback differs from confirmed fields")
    return {"url": url, "fields": actual}


def proof(state):
    return {"version": 1, "preview_digest": state["digest"], "status": state["status"], "state_sha256": digest(state)}


def save_state(run, state):
    # Either both atomic replacements finish, or reopening this run fails closed before gh.
    write_json(run / "write-proof.json", proof(state))
    write_json(run / "state.json", state)


def load_state(run):
    remedy = "inspect GitHub manually before preparing a fresh run; do not resend"
    try:
        preview = read_json(run / "preview.json")
        r = validate(preview["request"])
        require(command(r) == preview["command"], "stored command mismatch")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"missing or invalid write preview; {remedy}") from exc
    try:
        state = read_json(run / "state.json")
        require(state["digest"] == digest(preview) and read_json(run / "write-proof.json") == proof(state),
                "write evidence mismatch")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"write evidence missing or inconsistent; inspect {target_url(r)} manually "
                         "before preparing a fresh run; do not resend") from exc
    return preview, state


def unverified(run, preview, state, exc):
    state.update(status="unverified", error=redact(str(exc)))
    request = preview["request"]
    if request["operation"] in ("create-issue", "comment") and not state.get("receipt"):
        # Querying lists cannot establish authorship or identify this specific dispatch.
        state["manual_check_url"] = target_url(request)
    save_state(run, state)
    return state


def reconcile(run, preview, state):
    try:
        state["verified"] = verify(preview, state)
        state["status"] = "verified"
        state.pop("error", None)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return unverified(run, preview, state, exc)
    save_state(run, state)
    return state


def handle(args, run):
    preview_file = run / "preview.json"
    if args.stage == "prepare":
        r = validate(read_json(args.request))
        if any((run / name).exists() for name in ("preview.json", "state.json", "write-proof.json")):
            saved, state = load_state(run)
            require(saved["request"] == r, "different request: use a new run directory")
            require(state["status"] == "prepared", "this run is already used; inspect status")
            return dict(saved, **state)
        preview = dict(make_preview(r), preview_id=secrets.token_hex(16))
        state = {"status": "prepared", "digest": digest(preview)}
        write_json(preview_file, preview)
        save_state(run, state)
        return dict(preview, **state)

    preview, state = load_state(run)
    r = preview["request"]
    if args.stage == "status":
        if state["status"] == "unverified" and state.get("manual_check_url") and not state.get("receipt"):
            return state
        if state["status"] in {"executing", "unverified"}:
            return reconcile(run, preview, state)
        return state
    require(args.confirm == state["digest"], "confirmation must match the complete preview digest")
    if state["status"] == "verified":
        return state
    require(state["status"] == "prepared", "already attempted or stale; inspect status")
    if dict(make_preview(r, preparing=False), preview_id=preview["preview_id"]) != preview:
        state.update(status="stale")
        save_state(run, state)
        raise ValueError("GitHub target changed; prepare a new preview")
    state.update(status="executing")
    save_state(run, state)
    event(run, "repo-write", "dispatch", "executing", digest=state["digest"],
          repository=r["repository"], number=r.get("number"), operation=r["operation"])
    try:
        body = r.get("body", "")
        result = gh(*preview["command"][1:], body=body if body_args(body)[0] == "--body-file" else None)
        if r["operation"] in {"create-issue", "comment"}:
            receipt_number(r, result)
            state["receipt"] = result
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return unverified(run, preview, state, exc)
    if "receipt" in state:
        save_state(run, state)
    return reconcile(run, preview, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="stage", required=True)
    for name in ("prepare", "apply", "status"):
        sub = subs.add_parser(name)
        sub.add_argument("--run", type=Path, required=name != "prepare",
                         help="preview and receipt directory (new prepare defaults to ~/.work-agent/writes/)")
        if name == "prepare":
            sub.add_argument("--request", type=Path, required=True)
        elif name == "apply":
            sub.add_argument("--confirm", required=True)
    args = parser.parse_args()
    run = run_path(parser, args.run, "repo-write")
    started = time.monotonic()
    try:
        with locked(run):
            event(run, "repo-write", args.stage, "started")
            output = handle(args, run)
            event(run, "repo-write", args.stage, output["status"], started=started, digest=output["digest"],
                  evidence="preview.json" if args.stage == "prepare" else "state.json",
                  error=output.get("error"))
        # One copy of a long body is sufficient for the full preview. Keep exact fields on disk.
        if args.stage == "prepare" and "--body-file" in output["command"]:
            output["expected"] = {k: v for k, v in output["expected"].items() if k != "body"}
        if "verified" in output and "fields" in output["verified"]:
            fields = output["verified"]["fields"]
            if "body" in fields:
                output["verified"]["body_bytes"] = len(fields.pop("body").encode())
        if args.run is None:
            output["run"] = str(run)
        print(json.dumps(clean(output), ensure_ascii=False))
        return 0 if args.stage == "status" or output["status"] in {"verified", "prepared"} else 1
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        message = redact(str(exc))
        try:
            event(run, "repo-write", args.stage, "error", started=started, error=message)
        except (OSError, ValueError):
            pass
        print(json.dumps({"status": "error", "error": message, "run": redact(str(run))}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
