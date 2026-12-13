"""Collect facts from pinned Git objects without checking out the PR."""

import os
import subprocess
from pathlib import Path

from tasklog import event


def git(repo, *args, direct=False, input_bytes=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
    command = ["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
               "-c", "http.lowSpeedLimit=256", "-c", "http.lowSpeedTime=20"]
    if direct:
        command += ["-c", "http.proxy="]
        env = {k: v for k, v in env.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
    return subprocess.run(command + list(args), env=env, stdout=subprocess.PIPE,
                          input=input_bytes or b"", stderr=subprocess.PIPE,
                          timeout=120, check=True).stdout


def oid(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def verify_objects(repo, shas, kind):
    # cat-file can exit 0 for a missing object. Check every returned identity and type.
    records = git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                  input_bytes=("\n".join(shas) + "\n").encode())
    if records.splitlines() != [f"{sha} {kind}".encode() for sha in shas]:
        raise ValueError(f"missing or invalid Git evidence ({kind}); refresh the source")


def verify_paths(repo, before, after, items):
    """Git need not open the blobs for a binary, mode-only or rename-only display."""
    old = {r.get("old_path", r["path"]) for r in items if r["status"] != "A"}
    new = {r["path"] for r in items if r["status"] != "D"}
    blobs = set()
    for revision, paths in ((before, old), (after, new)):
        if not paths:
            continue
        rows = git(repo, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", revision, "--", *sorted(paths))
        seen = set()
        for row in rows.split(b"\0"):
            if not row:
                continue
            header, name = row.split(b"\t", 1)
            mode, kind, sha = header.split()
            seen.add(name.decode())
            if kind == b"blob":
                blobs.add(sha.decode())
            elif mode != b"160000":  # A gitlink references a commit in a different repository.
                raise ValueError("expected a file or a submodule in the selected snapshot")
        if seen != paths:
            raise ValueError("selected paths disagree with the Git snapshot")
    if blobs:
        verify_objects(repo, sorted(blobs), "blob")


def verify_refs(repo, meta, local):
    for side in ("base", "head"):
        branch = meta[side]["ref"]
        git(repo, "check-ref-format", "refs/heads/" + branch)
        ref = "refs/heads/" + branch if local else "refs/work-agent/" + side
        if oid(repo, ref) != meta[side]["sha"]:
            raise ValueError(f"{side} SHA changed between API and Git; refresh metadata and collect again")


def common_base(repo, base, head):
    try:
        bases = git(repo, "merge-base", "--all", base, head).decode().split()
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        return None
    if len(bases) != 1:
        raise ValueError("ambiguous merge base; inspect the merge history manually")
    return bases[0]


def fetch(run, repo, meta):
    """Only fetch the target branch and PR ref. Deepen when history is incomplete."""
    github = meta["platform"] == "github"
    host = "github.com" if github else "gitcode.com"
    remote = f"https://{host}/{meta['repository']}.git"
    namespace = "pull" if github else "merge-requests"
    args = (remote, f"+refs/heads/{meta['base']['ref']}:refs/work-agent/base",
            f"+refs/{namespace}/{meta['number']}/head:refs/work-agent/head")
    if not repo.exists():
        git(run, "init", "--quiet", "--bare", str(repo))
    git(repo, "check-ref-format", "refs/heads/" + meta["base"]["ref"])
    direct = not github
    for depth in ("--depth=32", "--deepen=468", "--deepen=1500", "--unshallow"):
        event(run, "pr-explain", "fetch", "started", depth=depth)
        try:
            git(repo, "fetch", "--quiet", "--no-tags", depth, *args, direct=direct)
        except subprocess.CalledProcessError:
            if not any(key.lower() in ("http_proxy", "https_proxy", "all_proxy") for key in os.environ):
                raise
            direct = not direct
            git(repo, "fetch", "--quiet", "--no-tags", depth, *args, direct=direct)
        verify_refs(repo, meta, local=False)
        event(run, "pr-explain", "fetch", "ok", depth=depth)
        base, head = meta["base"]["sha"], meta["head"]["sha"]
        ancestor = common_base(repo, base, head)
        if git(repo, "rev-parse", "--is-shallow-repository").strip() == b"false":
            break
        if ancestor:
            # A shallow side branch in the PR can hide commits even with a known base.
            boundary = (repo / "shallow").read_bytes().splitlines()
            if not set(boundary).intersection(git(repo, "rev-list", base + ".." + head).splitlines()):
                break
    if not ancestor:
        raise ValueError("no common ancestor; check target and PR refs")
    return ancestor


def diff_files(repo, ancestor, head):
    # NUL delimiters keep whitespace, newlines and renames unambiguous.
    options = ("--no-ext-diff", "--no-textconv", "--find-renames", "-z", ancestor, head, "--")
    statuses = iter(git(repo, "diff", "--name-status", *options).split(b"\0"))
    counts = iter(git(repo, "diff", "--numstat", *options).split(b"\0"))
    files = []
    for status in statuses:
        if not status:
            break
        previous = next(statuses) if status.startswith(b"R") else None
        path = next(statuses)
        added, deleted, counted = next(counts).split(b"\t", 2)
        if previous is not None:
            if counted or next(counts) != previous:
                raise ValueError("Git rename statistics disagree")
            counted = next(counts)
        if counted != path:
            raise ValueError("Git file statistics disagree")
        item = {"path": path.decode(), "status": chr(status[0]),
                "additions": None if added == b"-" else int(added),
                "deletions": None if deleted == b"-" else int(deleted)}
        if previous is not None:
            item["old_path"] = previous.decode()
        files.append(item)
    return files


def evidence(run, repo, meta, local):
    base, head = meta["base"]["sha"], meta["head"]["sha"]
    if local:
        verify_refs(repo, meta, local=True)
        if git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true":
            raise ValueError("offline replay requires a complete repository")
        ancestor = common_base(repo, base, head)
        if not ancestor:
            raise ValueError("no common ancestor")
    else:
        ancestor = fetch(run, repo, meta)
    log = git(repo, "log", "-z", "--format=%H %s", base + ".." + head)
    commits = [line.decode(errors="replace") for line in log.split(b"\0") if line]
    files = diff_files(repo, ancestor, head)
    return dict(base_sha=base, head_sha=head, merge_base_sha=ancestor, files=files,
                commits=commits, git_dir=str(repo), source="replay" if local else "remote")
