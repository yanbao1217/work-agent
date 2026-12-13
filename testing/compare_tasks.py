"""Replay a fixed Git change and a two-round development task on two trusted versions."""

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
    git(root, "init", "--quiet", "source")
    git(root / "source", "-c", "user.name=Replay", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-qm", "Initial")
    return old


def pr_task(app, run, baseline, batch, call, context):
    def pr(*args):
        raw = call(app / "codex", "tools/pr_explain.py", *args, "--run", run)
        context.append(raw)
        return json.loads(raw)

    meta = pr("collect", URL, "--source", baseline, "--metadata", baseline.parent / "meta.json")
    names = [row["path"] for row in pr("inspect", "--limit", "200")["files"]]
    require(meta["head_sha"] == CHANGE and meta["merge_base_sha"] == meta["base_sha"], "wrong comparison")
    require(names == git(baseline, "diff", "--name-only", CHANGE + "^", CHANGE).splitlines(), "incomplete list")
    flags = ["--path=" + path for path in FILES]
    if batch:
        patches = pr("inspect", "--limit", "200", *flags)["patches"]
        require([p["path"] for p in patches] == list(FILES), "files missing or reordered")
    else:
        patches = [pr("inspect", "--limit", "200", flag) for flag in flags]
    for name, item in zip(FILES, patches):
        reference = command(baseline, "git", "diff", "--no-ext-diff", "--no-textconv",
                            CHANGE + "^", CHANGE, "--", name)
        require(not item["clipped"] and item["diff"] == reference.removesuffix("\n"), f"incomplete diff: {name}")
    return {"files": len(names), "checked_patches": len(FILES), "head": meta["head_sha"]}


def native_task(app, run, baseline, compact, call, context):
    example = baseline / "examples/agent-loop"

    def stage(name, *args):
        call(app, "-m", "work_agent", "native", name, "--output", run, *args)
        raw = (run / ("progress.json" if compact else "report.json")).read_text()
        context.append(raw)
        return json.loads(raw)

    initial = stage("init", "--repo", baseline.parent / "source", "--spec", example / "spec.md", "--max-iterations", "2")
    suite = run / "acceptance"
    call(run, example / "prepare.py", WA_ACCEPTANCE=str(suite))
    (suite / "test_acceptance.py").write_text(
        "import unittest, runpy\nfrom pathlib import Path\nclass Contract(unittest.TestCase):\n"
        "    def test_search(self):\n"
        "        runpy.run_path(str(Path(__file__).with_name('acceptance.py')), run_name='__main__')\n")
    stage("freeze")
    for number, verdict in enumerate(("fail", "pass"), 1):
        feedback = run / "iteration-001/feedback.txt"
        call(run / "work", example / "work.py", WA_ITERATION=str(number), WA_FEEDBACK=str(feedback))
        measured = stage("measure")
        info = measured if compact else measured["iterations"][-1]
        folder = run / f"iteration-{number:03d}"
        result = json.loads((run / info["results"]).read_text())
        require(result["exit_code"] == 2 - number and not result["timed_out"], "wrong measurement")
        stdout = (folder / "runner.stdout").read_text()
        require("oracle cases=392, translation checks=392, duplication checks=392" in stdout, "incomplete oracle")
        require(f"actual {1024 if number == 1 else 10};" in stdout, "wrong read count")
        review = call(run, example / "review.py", WA_CANDIDATE=str(run / info["review_checkout"]),
                      WA_CANDIDATE_SHA=measured["candidate"], WA_RESULTS=str(run / info["results"]),
                      WA_BASE_SHA=initial["base"])
        reason = run / f"review-{number}.txt"
        reason.write_text(review)
        final = stage("decide", "--candidate", measured["candidate"], "--verdict", verdict, "--reason-file", reason)
        if number == 1:
            context.append(feedback.read_text())
    require(final["status"] == "passed", "repair failed")
    return {"rounds": 2, "result": "passed", "tree": git(run / "work", "rev-parse", "HEAD^{tree}")}


def replay(task, app, run, baseline, optimized, count):
    calls = 0
    context = []

    def call(cwd, *argv, **env):
        nonlocal calls
        calls += 1
        return command(cwd, sys.executable, "-B", *argv, **env)

    start = time.perf_counter()
    outcome = task(app, run, baseline, optimized, call, context)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    return dict(ms=elapsed, python_calls=calls, handoff=sum(map(count, context)), outcome=outcome)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=CHANGE, help="trusted reference revision with the original single-file CLI")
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
    results = {"baseline": base, "unit": "o200k_base" if args.tokens else "characters", "python": sys.version.split()[0]}
    with tempfile.TemporaryDirectory(prefix="outcomes-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as tmp:
        root = Path(tmp)
        old = fixtures(root, base)
        for task in (pr_task, native_task):
            data = results[task.__name__] = {"before": [], "after": []}
            for i in range(args.repeat):
                for label in (("before", "after") if i % 2 == 0 else ("after", "before")):
                    optimized = label == "after"
                    run = root / f"{task.__name__}-{i}-{label}"
                    entry = replay(task, ROOT if optimized else old, run, old, optimized, count)
                    data[label].append(entry)
                    require(entry["outcome"] == data["before"][0]["outcome"], "different deliverables")
            data["median"] = {key: {metric: statistics.median(x[metric] for x in rows)
                                    for metric in ("ms", "python_calls", "handoff")} for key, rows in data.items()}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
