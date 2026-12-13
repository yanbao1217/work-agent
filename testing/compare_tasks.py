"""Replay a fixed Git change and a two-round development task on two trusted versions."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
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


def native_task(app, run, baseline, call, context, brief=False, review_file=False):
    example = baseline / "examples/agent-loop"
    method = "--brief" if brief else None

    def stage(name, *args):
        nonlocal method
        flags = ("--brief",) if brief else ()
        raw = call(app, "-m", "work_agent", "native", name, "--output", run, *flags, *args)
        if not brief:
            if name == "init":
                method = "progress.json" if (run / "progress.json").exists() else "report.json"
            raw = (run / method).read_text()
        context.append(raw)
        return json.loads(raw)

    initial = stage("init", "--repo", baseline.parent / "source", "--spec", example / "spec.md", "--max-iterations", "2")
    suite = run / "acceptance"
    call(run, example / "prepare.py", WA_ACCEPTANCE=str(suite))
    (suite / "test_acceptance.py").write_text(
        "import unittest, runpy\nfrom pathlib import Path\nclass Contract(unittest.TestCase):\n"
        "    def test_search(self):\n"
        "        runpy.run_path(str(Path(__file__).with_name('acceptance.py')), run_name='__main__')\n")
    frozen = stage("freeze")
    require(initial["phase"] == "prepare" and frozen["phase"] == "work", "wrong dispatch")
    for number in (1, 2):
        feedback = run / "iteration-001/feedback.txt"
        call(run / "work", example / "work.py", WA_ITERATION=str(number), WA_FEEDBACK=str(feedback))
        measured = stage("measure")
        folder = run / f"iteration-{number:03d}"
        if brief:
            require(measured["round"] == folder.name, "wrong round")
            results, snapshot = folder / "results.json", folder / "review-candidate"
        else:
            info = measured if method == "progress.json" else measured["iterations"][-1]
            results, snapshot = run / info["results"], run / info["review_checkout"]
        result = json.loads(results.read_text())
        require(measured["phase"] == "review" and result["candidate"] == measured["candidate"], "wrong candidate")
        if brief:
            require(measured["runner_exit_code"] == result["exit_code"] and
                    measured["timed_out"] is result["timed_out"], "misleading brief")
        require(result["exit_code"] == 2 - number and not result["timed_out"], "wrong measurement")
        stdout = (folder / "runner.stdout").read_text()
        require("oracle cases=392, translation checks=392, duplication checks=392" in stdout, "incomplete oracle")
        require(f"actual {1024 if number == 1 else 10};" in stdout, "wrong read count")
        review = call(run, example / "review.py", WA_CANDIDATE=str(snapshot),
                      WA_CANDIDATE_SHA=measured["candidate"], WA_RESULTS=str(results),
                      WA_BASE_SHA=initial["base"])
        verdict = "fail" if result["exit_code"] else "pass"
        if review_file:
            decision = folder / "decision.json"
            decision.write_text(json.dumps(dict(candidate=result["candidate"], verdict=verdict, reason=review)))
            final = stage("decide", "--review-file", decision)
        else:
            reason = run / f"review-{number}.txt"
            reason.write_text(review)
            final = stage("decide", "--candidate", measured["candidate"], "--verdict", verdict, "--reason-file", reason)
        saved = json.loads((folder / "review.json").read_text())
        require(saved["candidate"] == measured["candidate"] and saved["verdict"] == verdict
                and saved["reason"].strip() == review.strip(), "wrong review record")
        require(final["candidate"] == measured["candidate"] and
                final["phase"] == ("work" if number == 1 else "complete"), "wrong decision")
        if number == 1:
            context.append(feedback.read_text())
    require(final["status"] == "passed", "repair failed")
    return {"rounds": 2, "result": "passed", "tree": git(run / "work", "rev-parse", "HEAD^{tree}")}, method


def native_handoff(text, app):
    # Deployment path length and unittest wall time depend on the host, not the task.
    path = str((app / "work_agent").resolve()) + os.sep
    return re.sub(r"(?m)^(Ran \d+ tests? in )\d+(?:\.\d+)?s$", r"\1<TIME>s",
                  text.replace(path, "work_agent/"))


def focused_result(raw, facts):
    """Return the literal sed suffix only for the known, pretty-printed result layout."""
    metadata = ("argv", "cwd", "stdout", "stderr")
    keys = tuple(facts)
    if keys[:5] != (*metadata, "timed_out") or "candidate" not in facts or facts.keys() - {
        *metadata, "timed_out", "exit_code", "candidate", "delta_from", "tests_passed", "stderr_is_progress"
    }:
        return None
    if (not isinstance(facts["argv"], list) or not facts["argv"] or not all(isinstance(arg, str) for arg in facts["argv"])
            or not all(isinstance(facts[k], str) and facts[k] for k in metadata[1:])
            or type(facts["timed_out"]) is not bool or type(facts.get("exit_code")) is not int
            or not all(isinstance(facts[k], str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", facts[k])
                       for k in ("candidate", "delta_from") if k in facts)):
        return None
    if facts["exit_code"] == 0 or "tests_passed" in facts or "stderr_is_progress" in facts:
        if (type(facts.get("tests_passed")) is not int or facts["tests_passed"] <= 0
                or type(facts.get("stderr_is_progress")) is not bool or facts["exit_code"] != 0 or facts["timed_out"]):
            return None
    head, marker, rest = raw.partition('\n  "timed_out":')
    if not marker or not head.rstrip().endswith(",") or "\r" in raw or not raw.endswith("\n"):
        return None
    tail = marker[1:] + rest
    # Check what sed omits and emits, retaining duplicate keys and allowing equivalent JSON escaping.
    try:
        omitted = json.loads(head.rstrip()[:-1] + "}", object_pairs_hook=list)
        emitted = json.loads("{" + tail, object_pairs_hook=list)
    except json.JSONDecodeError:
        return None
    items = list(facts.items())
    return tail if omitted == items[:4] and emitted == items[4:] else None


def review_material(app, run, count):
    """Estimate the two review inputs separately from controller handoffs and timed work."""
    rows, previous = [], None
    for number in (1, 2):
        folder = run / f"iteration-{number:03d}"

        def size(name):
            raw = (folder / name).read_text()
            if name == "runner.stderr":
                raw = native_handoff(raw.replace(str(run), "$RUN"), app)
            return count(raw)

        raw = (folder / "results.json").read_bytes().decode("utf-8")
        facts = json.loads(raw)
        require(isinstance(facts, dict) and {"candidate", "exit_code", "timed_out"} <= facts.keys(),
                "incomplete native runner facts")
        patch = "candidate.diff"
        if "delta_from" in facts:
            require(previous and previous == facts["delta_from"], "review delta starts at the wrong candidate")
            patch = "delta.diff"
        previous = facts["candidate"]
        # This fixture has exactly one enclosing unittest. Its stdout carries the actual oracle and budget.
        progress = (facts["exit_code"] == 0 and facts["timed_out"] is False
                    and type(facts.get("tests_passed")) is int and facts["tests_passed"] == 1
                    and facts.get("stderr_is_progress") is True)
        # Keep the original selected/full normalization, including universal newlines.
        normalized = raw.replace("\r\n", "\n").replace("\r", "\n").replace(str(run), "$RUN")
        result_size = count(native_handoff(normalized, app))
        snippet = focused_result(raw, facts)
        stdout = size("runner.stdout")
        full, stderr = size("candidate.diff"), size("runner.stderr")
        selected = full if patch == "candidate.diff" else size(patch)
        logs_and_patch = stdout + selected + (0 if progress else stderr)
        rows.append(dict(patch=patch, read_stderr=not progress, full=result_size + stdout + full + stderr,
                         selected=result_size + logs_and_patch,
                         focused=(result_size if snippet is None else count(snippet)) + logs_and_patch))
    return rows


def replay(task, app, run, baseline, count, **options):
    calls = 0
    context = []

    def call(cwd, *argv, **env):
        nonlocal calls
        calls += 1
        return command(cwd, sys.executable, "-B", *argv, **env)

    start = time.perf_counter()
    outcome, method = task(app, run, baseline, call, context, **options)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    if task == native_task:
        stages = ("init", "freeze", "measure1", "decide1", "feedback", "measure2", "decide2")
        require(len(context) == len(stages), "missing stage handoff")
        costs = [count(native_handoff(text, app)) for text in context]
        options["by_stage"] = dict(zip(stages, costs))
        options["review_material"] = review_material(app, run, count)
    else:
        costs = list(map(count, context))
    return dict(ms=elapsed, python_calls=calls, handoff=sum(costs), outcome=outcome,
                method=method, **options)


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
        native_probe = ("-m", "work_agent", "native", "decide", "--help")
        native = {}
        for app in (old, ROOT):
            flags = command(app, sys.executable, "-B", *native_probe).split()
            native[app] = {"brief": "--brief" in flags, "review_file": "--review-file" in flags}
        results["setup"] = {"probe": "pr_explain.py collect --help", "native_probe": " ".join(native_probe),
                            "python_calls_per_side": 2}
        for task in (pr_task, native_task):
            data = results[task.__name__] = {"before": [], "after": []}
            for i in range(args.repeat):
                for label in (("before", "after") if i % 2 == 0 else ("after", "before")):
                    # Equal-length paths keep run names from inflating one handoff.
                    app, side = (old, "A") if label == "before" else (ROOT, "B")
                    run = root / f"{task.__name__}-{i}-{side}"
                    options = {"inventory": inventories[app]} if task == pr_task else native[app]
                    entry = replay(task, app, run, old, count, **options)
                    data[label].append(entry)
                    require(entry["outcome"] == data["before"][0]["outcome"], "different deliverables")
            data["median"] = {key: {metric: statistics.median(x[metric] for x in rows)
                                    for metric in ("ms", "python_calls", "handoff")} for key, rows in data.items()}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
