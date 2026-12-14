"""Read PR metadata, pin Git evidence and retrieve bounded slices for analysis."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pr_git import evidence, git, verify_objects, verify_paths, verify_refs
from tasklog import clean, event, locked, redact, run_path, write_json


SKILL = "pr-explain"
MAX_PATHS = 4
PAGE_CHARS = 12000
NAME = r"(?!\.{1,2}(?:[/#]|$))[A-Za-z0-9_.][A-Za-z0-9_.-]*"
URL_PATH = re.compile(rf"/({NAME}/{NAME})/(pull|pulls|merge_requests)/([1-9][0-9]*)(?:/(?:files|commits|diff))?/?")
ISSUE = re.compile(rf"(?:(?:https://(github\.com|gitcode\.com)/({NAME}/{NAME})/issues/)|(?<![\w/])(?:({NAME}/{NAME}))?#)([1-9][0-9]*)\b")


def parse_url(url):
    if not isinstance(url, str) or re.search(r"[\s\x00-\x1f]", url):
        raise ValueError("invalid PR URL")
    parts = urlsplit(url)
    match = URL_PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc not in ("github.com", "gitcode.com") or not match:
        raise ValueError("expected an HTTPS GitHub or GitCode PR URL")
    repository, route, number = match.groups()
    if parts.netloc == "github.com" and route != "pull":
        raise ValueError("use /pull/N on GitHub")
    return dict(platform=parts.netloc.split(".")[0], repository=repository, number=int(number))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(identity, resource):
    github = identity["platform"] == "github"
    token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")) if github else os.getenv("GITCODE_TOKEN")
    if not github and not token:
        raise ValueError("configure GITCODE_TOKEN locally for GitCode")
    # Respect the user's GitHub CLI login. Do not put credentials in URLs or argv.
    if github and not token and shutil.which("gh"):
        result = subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "GET", resource],
                                timeout=35, capture_output=True, stdin=subprocess.DEVNULL)
        if not result.returncode:
            return json.loads(result.stdout)
        status = re.search(rb"HTTP (\d{3})", result.stderr)
        if status or b"gh auth login" not in result.stderr:
            raise ValueError("GitHub API failed: " + (status[0].decode() if status else "check auth/network"))
    prefix = "https://api.github.com/" if github else "https://api.gitcode.com/api/v5/"
    headers = {"Accept": "application/json", "User-Agent": "work-agent"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with build_opener(NoRedirect()).open(Request(prefix + resource, headers=headers), timeout=30) as stream:
            return json.load(stream)
    except HTTPError as exc:
        raise ValueError(f"API HTTP {exc.code}: check access, limits or URL") from None
    except URLError:
        raise ValueError("API connection failed; check network and proxy") from None


def matches_repo(identity, name):
    if not isinstance(name, str):
        return False
    if identity["platform"] == "github":
        return name.casefold() == identity["repository"].casefold()
    return name == identity["repository"]


def metadata(identity, raw):
    if not isinstance(raw, dict) or type(raw.get("number")) is not int or raw["number"] != identity["number"]:
        raise ValueError("missing or mismatched PR number")
    if raw.get("html_url"):
        referenced = parse_url(raw["html_url"])
        if (any(referenced[k] != identity[k] for k in ("platform", "number"))
                or not matches_repo(identity, referenced["repository"])):
            raise ValueError("API response identifies another PR")
    if not isinstance(raw.get("title"), str) or not raw["title"].strip():
        raise ValueError("missing PR title")
    if raw.get("body") is not None and not isinstance(raw["body"], str):
        raise ValueError("invalid PR body")
    if raw.get("state") is not None and not isinstance(raw["state"], str):
        raise ValueError("invalid PR state")
    meta = dict(identity, title=raw["title"], body=raw.get("body") or "", state=raw.get("state"))
    for side in ("base", "head"):
        branch = raw.get(side)
        if not isinstance(branch, dict) or not isinstance(branch.get("ref"), str) or not branch["ref"]:
            raise ValueError(f"missing {side} ref")
        # A PR can come from a fork. Only the destination identifies the target repository.
        if side == "base" and branch.get("repo") is not None:
            repo = branch["repo"]
            if (not isinstance(repo, dict)
                    or "full_name" in repo and not matches_repo(identity, repo["full_name"])):
                raise ValueError("API base repository does not match the requested PR")
        sha = branch.get("sha")
        if not isinstance(sha, str) or not re.fullmatch("[0-9a-fA-F]{40}", sha):
            raise ValueError(f"missing or invalid {side} SHA")
        meta[side] = dict(ref=branch["ref"], sha=sha.lower())
    issues = set()
    for host, repo, shorthand, number in ISSUE.findall(meta["body"]):
        if not host or host == identity["platform"] + ".com":
            issues.add(f"{repo or shorthand or identity['repository']}#{number}")
    meta.update(title=redact(meta["title"]), body=redact(meta["body"]), issues=sorted(issues))
    if clean(meta) != meta:
        raise ValueError("credential found in PR identifiers")
    return meta


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(run):
    path = run / "summary.json"
    checkpoint = json.loads((run / "state.json").read_text(encoding="utf-8"))
    content = path.read_bytes()
    if (not isinstance(checkpoint, dict) or checkpoint.get("status") != "ready"
            or checkpoint.get("digest") != hashlib.sha256(content).hexdigest()):
        raise ValueError("incomplete or changed evidence; repeat collect")
    summary = json.loads(content)
    if not isinstance(summary, dict):
        raise ValueError("invalid summary; repeat collect")
    shas = [summary[k] for k in ("head_sha", "base_sha", "merge_base_sha")]
    if not all(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha) for sha in shas):
        raise ValueError("invalid Git evidence")
    verify_objects(summary["git_dir"], shas, "commit")
    return summary


def brief(summary, run, reused, file_limit=None):
    result = dict(status="ready", repository=summary["repository"], number=summary["number"],
                  title=summary["title"][:180], head_sha=summary["head_sha"],
                  base_sha=summary["base_sha"], merge_base_sha=summary["merge_base_sha"], source=summary["source"],
                  file_count=len(summary["files"]), commit_count=len(summary["commits"]),
                  issues=summary["issues"][:8], reused=reused, summary=str(run / "summary.json"),
                  report=summary["report"])
    if file_limit is not None:
        result["files"] = summary["files"][:file_limit]
        if file_limit < result["file_count"]:
            result["next_offset"] = file_limit
    return result


def collect(args, run):
    if args.files is not None and not 1 <= args.files <= 200:
        raise ValueError("--files must be between 1 and 200")
    identity = parse_url(args.url)
    if bool(args.source) != bool(args.metadata):
        raise ValueError("--source and --metadata must be supplied together")
    repo = args.source.resolve(strict=True) if args.source else run / "repo.git"
    path = run / "summary.json"
    if (run / "preview.json").exists():
        raise ValueError("cannot reuse a GitHub write directory")
    cached = None
    if path.exists():
        try:
            cached = load(run)
            previous = cached
        except (FileNotFoundError, KeyError, ValueError, subprocess.CalledProcessError):
            # A crash can interrupt the two atomic replacements. Never trust a partial pair.
            previous = json.loads(path.read_bytes())
            event(run, SKILL, "checkpoint", "rebuild")
        if (not isinstance(previous, dict) or any(previous.get(k) != v for k, v in identity.items())
                or previous.get("git_dir") != str(repo)
                or previous.get("source") != ("replay" if args.source else "remote")):
            raise ValueError("different PR or source; choose another run directory")
    raw = json.loads(args.metadata.read_bytes()) if args.metadata else api(
        identity, f"repos/{identity['repository']}/pulls/{identity['number']}")
    meta = metadata(identity, raw)
    event(run, SKILL, "metadata", "ok", **identity, head=meta["head"]["sha"], base=meta["base"]["sha"])
    if cached and all(cached[k] == meta[k] for k in ("base", "head")):
        if args.source:
            verify_refs(repo, meta, local=True)
        if any(cached.get(k) != v for k, v in meta.items()):
            cached.update(meta)
            save(run, cached)
        return brief(cached, run, True, args.files)
    if not args.source and repo.exists() and any(repo.glob("*.lock")):
        # A killed fetch can leave lock/pack files. Keep them for diagnosis, never unlink a Git lock.
        preserved = Path(tempfile.mkdtemp(prefix="interrupted-", dir=run))
        repo.rename(preserved / "repo.git")
        event(run, SKILL, "fetch", "interrupted", preserved=preserved.name)
    facts = evidence(run, repo, meta, local=bool(args.source))
    event(run, SKILL, "diff", "ok", files=len(facts["files"]), commits=len(facts["commits"]),
          merge_base=facts["merge_base_sha"])
    report = f"docs/pr-explain/{meta['platform']}/{meta['repository']}/{meta['number']}/{facts['head_sha']}.md"
    summary = dict(meta, **facts, report=report)
    summary["commits"] = clean(summary["commits"])
    save(run, summary)
    return brief(summary, run, False, args.files)


def save(run, summary):
    path = run / "summary.json"
    write_json(path, summary)
    write_json(run / "state.json", {"status": "ready", "digest": digest(path)})


def excerpt(items, key, args):
    selected = items[args.offset:args.offset + args.limit]
    result = {"total": len(items), "offset": args.offset}
    if key in ("body", "diff"):
        text = redact("\n".join(selected))
        start = args.char_offset or 0
        if start > len(text):
            raise ValueError("--char-offset exceeds the selected text length")
        end = start + PAGE_CHARS
        result[key] = text[start:end]
        result["clipped"] = end < len(text)
        if args.char_offset is not None or len(text) > PAGE_CHARS:
            result["char_offset"] = start
        if len(text) > PAGE_CHARS:
            result["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if result["clipped"]:
            result["next_char_offset"] = end
    elif key == "commits":
        selected = clean(selected)
        result[key] = [item[:300] for item in selected]
        result["clipped"] = any(len(item) > 300 for item in selected)
    else:
        result[key] = clean(selected)
    return result


def inspect(args, run, summary=None):
    if summary is None:
        summary = load(run)
    if args.command == "status":
        return brief(summary, run, True)
    if args.command == "issue":
        if args.ref not in summary["issues"]:
            raise ValueError("use an exact owner/repo#number reference from summary.json")
        repository, number = args.ref.rsplit("#", 1)
        data = api(summary, f"repos/{repository}/issues/{number}")
        if (not isinstance(data, dict) or str(data.get("number")) != number
                or not isinstance(data.get("title"), str) or not isinstance(data.get("body") or "", str)):
            raise ValueError("invalid issue response")
        if data.get("repository_url") and summary["platform"] == "github":
            expected = f"https://api.github.com/repos/{repository}"
            if not isinstance(data["repository_url"], str) or data["repository_url"].casefold() != expected.casefold():
                raise ValueError("issue repository mismatch")
        path = run / "issues" / repository / (number + ".json")
        kind = "pr" if "pull_request" in data else "issue"
        write_json(path, clean(dict(ref=args.ref, kind=kind, title=data["title"], body=data.get("body") or "")))
        return {"issue": str(path), "kind": kind, "title": redact(data["title"])[:180]}
    if args.char_offset is not None:
        if args.char_offset < 0 or not (len(args.path or []) == 1 or (not args.path and args.section == "body")):
            raise ValueError("--char-offset requires body or one text path, with a nonnegative value")
    if not args.path:
        items = summary[args.section]
        return excerpt(items.splitlines() if args.section == "body" else items, args.section, args)
    if len(args.path) > MAX_PATHS or len(set(args.path)) != len(args.path):
        raise ValueError(f"request up to {MAX_PATHS} distinct paths per inspect")
    files = {item["path"]: item for item in summary["files"]}
    if any(path not in files for path in args.path):
        raise ValueError("path not in this PR")
    selected = [files[path] for path in args.path]
    verify_paths(summary["git_dir"], summary["merge_base_sha"], summary["head_sha"], selected)
    if len(selected) == 1:
        return patch_for(summary, selected[0], args)
    return {"patches": [dict(patch_for(summary, item, args), path=redact(item["path"])) for item in selected]}


def patch_for(summary, item, args):
    if item["additions"] is None:
        if args.char_offset is not None:
            raise ValueError("--char-offset requires a text diff")
        return {"binary": True, "path": redact(item["path"])}
    paths = [item["path"]]
    if "old_path" in item:
        paths.append(item["old_path"])
    patch = git(summary["git_dir"], "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                "--find-renames", summary["merge_base_sha"], summary["head_sha"], "--", *paths)
    lines = patch.decode(errors="replace").splitlines()
    return excerpt(lines, "diff", args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("collect", "status", "inspect", "issue"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--run", type=Path, required=name != "collect",
                         help="PR cache directory (new collect defaults to /tmp/work-agent/)")
        if name == "collect":
            cmd.add_argument("url")
            cmd.add_argument("--source", type=Path)
            cmd.add_argument("--metadata", type=Path)
            cmd.add_argument("--files", type=int, metavar="N", help="include the first 1..200 changed files")
        elif name == "inspect":
            view = cmd.add_mutually_exclusive_group()
            view.add_argument("--path", action="append", help=f"repeat for up to {MAX_PATHS} changed files")
            view.add_argument("--section", choices=("files", "body", "commits", "issues"), default="files")
            cmd.add_argument("--offset", type=int, default=0)
            cmd.add_argument("--char-offset", type=int, help="Unicode offset within the selected body or diff lines")
            cmd.add_argument("--limit", type=int, default=30)
        elif name == "issue":
            cmd.add_argument("--ref", required=True)
    args = parser.parse_args()
    run = run_path(parser, args.run, SKILL)
    started = time.monotonic()
    try:
        with locked(run):
            info = {}
            if args.command == "collect" and args.files is not None:
                info["file_limit"] = args.files
            if args.command == "inspect":
                info.update(section="diff" if args.path else args.section, path=args.path,
                            offset=args.offset, limit=args.limit, char_offset=args.char_offset)
            if args.command == "issue":
                info.update(ref=args.ref)
            event(run, SKILL, args.command, "started", **info)
            if args.command == "inspect" and (args.offset < 0 or not 1 <= args.limit <= 200):
                raise ValueError("need offset >= 0 and limit 1..200")
            if args.command == "collect":
                result = snapshot = collect(args, run)
            else:
                snapshot = load(run)
                result = inspect(args, run, snapshot)
            event(run, SKILL, args.command, "ok", started=started, reused=result.get("reused"),
                  head=snapshot["head_sha"], merge_base=snapshot["merge_base_sha"],
                  evidence=result.get("issue", "summary.json"),
                  clipped=any(row.get("clipped") for row in result.get("patches", [result])))
        # Inspect redacts text before slicing; another regex pass on a fragment can change its contents.
        output = result if args.command == "inspect" else clean(result)
        if args.run is None:
            output["run"] = redact(str(run))
        print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        error = redact(str(exc)) if not isinstance(exc, subprocess.SubprocessError) else (
            "command timed out" if isinstance(exc, subprocess.TimeoutExpired)
            else "Git failed; check refs, repository access and credentials")
        try:
            event(run, SKILL, args.command, "error", started=started, error=error)
        except (OSError, ValueError):
            pass
        print(json.dumps({"status": "error", "error": error, "run": redact(str(run))}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
