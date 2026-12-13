"""Compare PR evidence for a fixed local Git change on two trusted versions."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
CHANGE = "525708f4e13fad524f40c7fa2aefb43e0301036e"
FILES = ("codex/tools/pr_git.py", "codex/tools/tasklog.py", "testing/skill_cost.py", "codex/native.md")
URL = "https://github.com/yanbao1217/work-agent/pull/1"  # Local REST fixture only.


def command(cwd, *argv, **env):
    process = subprocess.run(argv, cwd=cwd, env=dict(os.environ, **env),
                             capture_output=True, text=True, timeout=60)
    if process.returncode:
        raise RuntimeError(f"{argv[0]} failed: {process.stderr[-500:]}")
    return process.stdout


def git(cwd, *args):
    return command(cwd, "git", "-c", "core.hooksPath=" + os.devnull, *args).strip()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def fixtures(root, base):
    old = root / "baseline"
    git(root, "clone", "--quiet", "--no-local", "--no-checkout", ROOT, old)
    git(old, "checkout", "--quiet", "--detach", base)
    meta = dict(title="Codex skills", number=1, html_url=URL)
    for side, rev in (("base", CHANGE + "^"), ("head", CHANGE)):
        branch = "replay-" + side
        sha = git(old, "rev-parse", "--verify", rev)
        git(old, "update-ref", "refs/heads/" + branch, sha)
        meta[side] = dict(ref=branch, sha=sha)
    (root / "meta.json").write_text(json.dumps(meta))
    return old


def inventory_method(app):
    # Probe each CLI once during fixture setup. A failed command must stop the run.
    help_text = command(app / "codex", sys.executable, "-B", "tools/pr_explain.py", "collect", "--help")
    return "collect" if "--files" in help_text.split() else "inspect"


def pr_task(app, run, baseline, call, context, inventory="inspect"):
    def pr(*args):
        raw = call(app / "codex", "tools/pr_explain.py", *args, "--run", run)
        context.append(raw)
        return json.loads(raw)

    options = ("--files", "30") if inventory == "collect" else ()
    meta = pr("collect", URL, "--source", baseline, "--metadata", baseline.parent / "meta.json", *options)
    listing = meta if options else pr("inspect", "--limit", "200")
    files = listing["files"]
    require(meta["head_sha"] == CHANGE and meta["merge_base_sha"] == meta["base_sha"], "wrong comparison")
    require(meta["file_count"] == len(files) and "next_offset" not in listing, "incomplete list")
    # The fixed Git change fits in one page and has no binary or renamed files.
    statuses = [row["status"] + "\t" + row["path"] for row in files]
    counts = [f"{row['additions']}\t{row['deletions']}\t{row['path']}" for row in files]
    for flag, rows in (("--name-status", statuses), ("--numstat", counts)):
        require(rows == git(baseline, "diff", flag, CHANGE + "^", CHANGE).splitlines(), f"wrong list: {flag}")
    flags = ["--path=" + path for path in FILES]
    # Older argparse versions accept repeated --path but return only the last patch.
    # Reuse that response. Command failures or invalid patches must fail the comparison.
    response = pr("inspect", "--limit", "200", *flags)
    if "patches" in response:
        method = "batch"
        patches = response["patches"]
        require([p["path"] for p in patches] == list(FILES), "files missing or reordered")
    else:
        require(isinstance(response.get("diff"), str) and response.get("clipped") is False,
                "expected a batch or a complete legacy patch")
        method = "single"
        patches = [pr("inspect", "--limit", "200", flag) for flag in flags[:-1]] + [response]
    for name, item in zip(FILES, patches):
        reference = command(baseline, "git", "diff", "--no-ext-diff", "--no-textconv",
                            CHANGE + "^", CHANGE, "--", name)
        require(not item["clipped"] and item["diff"] == reference.removesuffix("\n"), f"incomplete diff: {name}")
    return {"files": len(files), "checked_patches": len(FILES), "head": meta["head_sha"]}, method


def replay(app, run, baseline, count, inventory):
    calls = 0
    context = []

    def call(cwd, *argv, **env):
        nonlocal calls
        calls += 1
        return command(cwd, sys.executable, "-B", *argv, **env)

    start = time.perf_counter()
    outcome, method = pr_task(app, run, baseline, call, context, inventory)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    return dict(ms=elapsed, python_calls=calls, handoff=sum(map(count, context)), outcome=outcome,
                method=method, inventory=inventory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=CHANGE, help="trusted reference revision to evaluate with its available capabilities")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--tokens", action="store_true", help="count o200k_base tokens using optional tiktoken")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    count = len
    if args.tokens:
        import tiktoken
        encoding = tiktoken.get_encoding("o200k_base")
        count = lambda s: len(encoding.encode_ordinary(s))
    base = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}")
    results = {"baseline": base, "candidate": git(ROOT, "rev-parse", "HEAD"),
               "candidate_dirty": bool(git(ROOT, "status", "--porcelain", "--untracked-files=normal")),
               "unit": "o200k_base" if args.tokens else "characters", "python": sys.version.split()[0]}
    with tempfile.TemporaryDirectory(prefix="outcomes-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as tmp:
        root = Path(tmp)
        old = fixtures(root, base)
        inventories = {app: inventory_method(app) for app in (old, ROOT)}
        results["setup"] = {"probe": "pr_explain.py collect --help", "python_calls_per_side": 1}
        data = results["pr_task"] = {"before": [], "after": []}
        for i in range(args.repeat):
            for label in (("before", "after") if i % 2 == 0 else ("after", "before")):
                app, side = (old, "A") if label == "before" else (ROOT, "B")
                entry = replay(app, root / f"pr-{i}-{side}", old, count, inventories[app])
                data[label].append(entry)
                require(entry["outcome"] == data["before"][0]["outcome"], "different deliverables")
        data["median"] = {key: {metric: statistics.median(x[metric] for x in rows)
                                for metric in ("ms", "python_calls", "handoff")} for key, rows in data.items()}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
