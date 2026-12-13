"""Persistent handoff points for a host that owns the work and test agents."""

import json
import shutil
import sys
import time
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

from .workflow import (
    WorkflowError, checkout, digest_file, digest_tree, git, invoke, pin_candidate,
    runner_files, scrub, write_json,
)


def add_parser(commands):
    native = commands.add_parser("native", help="coordinate host-managed work and test agents")
    stages = native.add_subparsers(dest="stage", required=True)
    for name in ("init", "freeze", "measure", "decide", "status"):
        stage = stages.add_parser(name)
        stage.add_argument("--output", type=Path, required=True)
        if name == "init":
            stage.add_argument("--repo", type=Path, required=True)
            stage.add_argument("--spec", type=Path, required=True)
            stage.add_argument("--max-iterations", type=int, default=3)
            stage.add_argument("--timeout-seconds", type=int, default=300)
        if name == "decide":
            stage.add_argument("--candidate", required=True)
            stage.add_argument("--verdict", choices=("pass", "fail"), required=True)
            stage.add_argument("--reason-file", type=Path, required=True)


def tree_hash(path):
    return digest_tree(path, sorted(item.relative_to(path) for item in path.rglob("*")))


def runner_command():
    return [sys.executable, "-I", "-B", str(Path(__file__).with_name("acceptance.py").resolve())]


def initialize(args, root, start):
    if min(args.max_iterations, args.timeout_seconds) < 1:
        raise WorkflowError("max-iterations and timeout-seconds must be positive")
    source = Path(git(args.repo, "rev-parse", "--show-toplevel")).resolve()
    if root == source or source in root.parents:
        raise WorkflowError("choose a new output directory outside the input repository")
    base = git(source, "rev-parse", "--verify", "HEAD^{commit}")
    spec = args.spec.resolve(strict=True)
    root.mkdir(parents=True, exist_ok=False)
    report = dict(mode="native", phase="prepare", status="running", base=base, candidate=None,
                  iterations=[], max_iterations=args.max_iterations, timeout_seconds=args.timeout_seconds)
    try:
        shutil.copyfile(spec, root / "spec")
        checkout(source, root / "base", base)
        checkout(root / "base", root / "work", base)
        (root / "acceptance").mkdir()
        report["spec_sha256"] = digest_file(root / "spec").hex()
        report["runner_files_sha256"] = runner_files(runner_command())
    except (OSError, ValueError, WorkflowError) as exc:
        report.update(status="error", phase="complete", error=scrub(str(exc)))
        raise
    finally:
        checkpoint(root, report)
        stage_event(root, "init", report, start, "error" if report["status"] == "error" else "ok", report.get("error"))
    return 0


@contextmanager
def exclusive(root):
    lock = root / ".stage-lock"
    try:
        handle = lock.open("x")
    except FileExistsError:
        raise WorkflowError("another stage holds this run; use a fresh output if it was interrupted") from None
    try:
        with handle:
            yield
    finally:
        lock.unlink()


def clean_at(path, sha, *, include_ignored=True):
    # One read-only Git call reports both the object ID and any tracked/ignored changes.
    flags = ["--ignored"] if include_ignored else []
    lines = git(path, "--no-optional-locks", "status", "--porcelain=v2", "--branch",
                "--untracked-files=normal", *flags).splitlines()
    return f"# branch.oid {sha}" in lines and all(line.startswith("# ") for line in lines)


def verify_materials(root, report):
    if (digest_file(root / "spec").hex() != report["spec_sha256"]
            or runner_files(runner_command()) != report["runner_files_sha256"]):
        raise WorkflowError("specification or fixed runner changed")
    if not clean_at(root / "base", report["base"]):
        raise WorkflowError("baseline changed")
    if "acceptance_sha256" in report and tree_hash(root / "acceptance") != report["acceptance_sha256"]:
        raise WorkflowError("acceptance suite changed after freeze")


def measure(root, report):
    number = len(report["iterations"]) + 1
    folder = root / f"iteration-{number:03d}"
    folder.mkdir()
    changes, candidate, review = folder / "candidate.diff", folder / "candidate", folder / "review-candidate"
    revision = pin_candidate(root / "work", report["base"], number, changes, candidate)
    entry = dict(iteration=number, candidate=revision, directory=str(folder), diff=str(changes),
                 checkout=str(candidate), review_checkout=str(review), status="measuring")
    report["iterations"].append(entry)
    report["candidate"] = revision
    suite = folder / "acceptance"
    shutil.copytree(root / "acceptance", suite, symlinks=True)
    variables = dict(SPEC=root / "spec", BASE=root / "base", BASE_SHA=report["base"],
                     CANDIDATE=candidate, CANDIDATE_SHA=revision, ACCEPTANCE=suite, ITERATION=number)
    runner = invoke("runner", runner_command(), candidate, variables, folder, report["timeout_seconds"])
    runner["candidate"] = revision
    entry["runner"] = runner
    entry["results"] = str(folder / "results.json")
    write_json(folder / "results.json", runner)
    if runner.get("launch_error"):
        raise WorkflowError(runner["launch_error"])
    if tree_hash(suite) != report["acceptance_sha256"]:
        raise WorkflowError("runner changed acceptance materials")
    checkout(root / "work", review, revision)
    entry["evidence_sha256"] = {str(p): digest_file(p).hex() for p in
                                (changes, Path(entry["results"]), Path(runner["stdout"]), Path(runner["stderr"]))}
    entry["status"] = "awaiting_review"
    report["phase"] = "review"


def check(condition, message):
    if not condition:
        raise WorkflowError(message)


def read_record(path):
    record = json.loads(path.read_text(encoding="utf-8"))
    check(isinstance(record, dict), f"invalid JSON record: {path}")
    return record


def verify_round(root, entry, number):
    folder = root / f"iteration-{number:03d}"
    files = dict(directory=folder, checkout=folder / "candidate", diff=folder / "candidate.diff",
                 results=folder / "results.json", review_checkout=folder / "review-candidate")
    check(entry.get("iteration") == number and all(entry.get(k) == str(v) for k, v in files.items()),
          f"round {number}: evidence paths or iteration mismatch")
    check(read_record(folder / "report.json") == entry, f"round {number}: round report differs")
    result = read_record(files["results"])
    sha = entry.get("candidate")
    check(result == entry.get("runner") and result.get("candidate") == sha and type(result.get("exit_code")) is int
          and type(result.get("timed_out")) is bool and (not result["timed_out"] or result["exit_code"] != 0)
          and result.get("argv") == runner_command() and result.get("cwd") == str(files["checkout"]),
          f"round {number}: runner result or candidate mismatch")
    stdout, stderr = folder / "runner.stdout", folder / "runner.stderr"
    check(result.get("stdout") == str(stdout) and result.get("stderr") == str(stderr), "runner log path mismatch")
    evidence = {str(p): digest_file(p).hex() for p in (files["diff"], files["results"], stdout, stderr)}
    check(entry.get("evidence_sha256") == evidence, "runner evidence or its manifest changed")
    check(git(files["checkout"], "rev-parse", "HEAD") == sha and clean_at(files["review_checkout"], sha),
          f"round {number}: measured or review checkout changed")
    if entry.get("status") == "awaiting_review":
        check(not (folder / "review.json").exists() and not (folder / "feedback.txt").exists(),
              "unfinished decision artifacts; inspect this run and start a fresh output")
        return
    review = read_record(folder / "review.json")
    check(entry.get("review") == review and review.get("candidate") == sha and review.get("verdict") in ("pass", "fail"),
          f"round {number}: review does not match the measured candidate")
    verdict = "passed" if review["verdict"] == "pass" and result["exit_code"] == 0 else "failed"
    check(entry.get("status") == verdict, f"round {number}: verdict contradicts fixed evidence")
    feedback = folder / "feedback.txt"
    check(entry.get("feedback") == str(feedback) and feedback.is_file(), "round feedback is missing")
    if "feedback_sha256" in entry:
        check(digest_file(feedback).hex() == entry["feedback_sha256"], "round feedback changed")


def verify_state(root, report):
    required = ("mode", "base", "candidate", "iterations", "max_iterations", "spec_sha256", "runner_files_sha256",
                "phase", "status", "timeout_seconds")
    check(all(k in report for k in required) and report["mode"] == "native", "incomplete native run report")
    verify_materials(root, report)
    rounds = report["iterations"]
    check(isinstance(rounds, list) and len(rounds) <= report["max_iterations"], "invalid iteration history")
    expected_dirs = {f"iteration-{i:03d}" for i in range(1, len(rounds) + 1)}
    actual_dirs = {p.name for p in root.glob("iteration-*") if p.name[10:].isdigit()}
    check(actual_dirs == expected_dirs, "incomplete iteration artifacts; inspect this run and start a fresh output")
    for number, entry in enumerate(rounds, 1):
        verify_round(root, entry, number)
        if number < len(rounds):
            check(entry["status"] == "failed", "only a rejected candidate can precede another round")
    last = rounds[-1] if rounds else {}
    check(report.get("candidate") == last.get("candidate"), "report candidate differs from the latest round")
    if rounds and report["phase"] in ("review", "complete"):
        check(clean_at(root / "work", last.get("candidate"), include_ignored=False),
              "work checkout differs from the measured candidate")
    if report["status"] == "error" and report["phase"] == "complete":
        return
    phase, status = ("work" if "acceptance_sha256" in report else "prepare"), "running"
    if rounds:
        check("acceptance_sha256" in report, "measured run missing frozen acceptance snapshot")
        if last["status"] == "awaiting_review":
            phase = "review"
        elif last["status"] == "passed" or len(rounds) == report["max_iterations"]:
            phase, status = "complete", last["status"]
    check((report["phase"], report["status"]) == (phase, status), "report phase/status contradicts fixed evidence")


def summary(report):
    phase = report["phase"]
    rounds = report["iterations"]
    value = dict(phase=phase, status=report["status"], base=report["base"], candidate=report["candidate"],
                 iteration=len(rounds), next={"prepare": "freeze", "work": "measure", "review": "decide",
                                               "complete": None}[phase])
    if rounds and report["status"] != "error":
        entry = rounds[-1]
        folder = Path(f"iteration-{len(rounds):03d}")
        if "runner" in entry:
            value.update(runner_exit_code=entry["runner"]["exit_code"], results=str(folder / "results.json"),
                         stdout=str(folder / "runner.stdout"), stderr=str(folder / "runner.stderr"),
                         diff=str(folder / "candidate.diff"), review_checkout=str(folder / "review-candidate"))
        if "feedback" in entry:
            value.update(feedback=str(folder / "feedback.txt"), review=str(folder / "review.json"))
    if report.get("error"):
        value["error"] = report["error"][:320]
    return value


def checkpoint(root, report):
    write_json(root / "report.json", report)
    write_json(root / "progress.json", summary(report))


def stage_event(root, stage, report, start, status, error=None):
    record = dict(timestamp=datetime.now(timezone.utc).isoformat(), stage=stage, status=status,
                  duration_ms=round((time.perf_counter() - start) * 1000, 2), evidence="report.json",
                  candidate=scrub(report["candidate"]) if isinstance(report.get("candidate"), str) else None,
                  base=scrub(report["base"]) if isinstance(report.get("base"), str) else None)
    if error:
        record["error"] = scrub(str(error))[:320]
    elif report.get("iterations"):
        entry = report["iterations"][-1]
        # A successful measurement command can still contain a failing test result.
        record.update(iteration=entry["iteration"], outcome=entry["status"],
                      runner_exit_code=entry["runner"]["exit_code"],
                      evidence=f"iteration-{entry['iteration']:03d}/report.json")
    with (root / "native.log").open("a", encoding="utf-8") as log:
        log.write(json.dumps(record, separators=(",", ":")) + "\n")


def failure_hint(runner):
    if runner["timed_out"]:
        return "runner timed out"
    if runner["exit_code"]:
        # Keep one bounded diagnostic; large outputs remain in the original evidence files.
        with Path(runner["stderr"]).open("rb") as log:
            log.seek(0, 2)
            log.seek(max(0, log.tell() - 8192))
            lines = log.read().decode(errors="replace").splitlines()
        for line in reversed(lines):
            if "Error:" in line or line.startswith(("FAIL:", "ERROR:")):
                return line[:320]
    return ""


def decide(report, verdict, reason):
    entry = report["iterations"][-1]
    folder = Path(entry["directory"])
    entry["review"] = dict(candidate=entry["candidate"], verdict=verdict, reason=reason)
    write_json(folder / "review.json", entry["review"])
    feedback = folder / "feedback.txt"
    runner = entry["runner"]
    message = [f"candidate {entry['candidate']}", f"runner exit {runner['exit_code']}",
               failure_hint(runner), f"review ({verdict}): {reason[:600]}",
               "See results.json, runner.stdout, runner.stderr, candidate.diff and review.json in this directory."]
    feedback.write_text("\n".join(line for line in message if line) + "\n", encoding="utf-8")
    entry["feedback"] = str(feedback)
    entry["feedback_sha256"] = digest_file(feedback).hex()
    passed = verdict == "pass" and entry["runner"]["exit_code"] == 0
    entry["status"] = "passed" if passed else "failed"
    if passed or len(report["iterations"]) >= report["max_iterations"]:
        report.update(phase="complete", status=entry["status"])
    else:
        report["phase"] = "work"


def status(root):
    lock = root / ".stage-lock"
    check(not lock.exists(), "active or interrupted stage; inspect the run before resuming")
    path = root / "report.json"
    before = path.stat()
    report = read_record(path)
    try:
        verify_state(root, report)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise WorkflowError("incomplete native evidence; inspect report.json and round artifacts") from exc
    after = path.stat()
    check(not lock.exists() and (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns),
          "run changed during inspection; read status again")
    print(json.dumps(summary(report), ensure_ascii=False, separators=(",", ":")))
    return 0


def advance(args):
    root = args.output.resolve()
    start = time.perf_counter()
    if args.stage == "init":
        code = initialize(args, root, start)
        print(root / "report.json")
        return code
    if args.stage == "status":
        return status(root)
    with exclusive(root):
        report = {}
        try:
            report = read_record(root / "report.json")
            code = advance_stage(args, root, report)
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            message = "invalid run record; inspect report.json and the saved round reports"
            stage_event(root, args.stage, report, start, "error", message)
            raise WorkflowError(message) from exc
        except (WorkflowError, OSError, ValueError, KeyboardInterrupt) as exc:
            stage_event(root, args.stage, report, start, "error", exc)
            raise
        stage_event(root, args.stage, report, start, "failed" if code else "ok")
    print(root / "report.json")
    return code


def advance_stage(args, root, report):
    expected = {"freeze": "prepare", "measure": "work", "decide": "review"}[args.stage]
    check(report.get("mode") == "native" and report.get("phase") == expected,
          f"{args.stage} requires native phase {expected}")
    if args.stage == "decide":
        check(args.candidate == report["candidate"], "review verdict must name the measured candidate")
        reason = scrub(args.reason_file.read_text(encoding="utf-8")).strip()
        check(reason, "supply a nonempty review reason")
    if args.stage == "freeze":
        check((root / "acceptance/test_acceptance.py").is_file(), "prepare acceptance/test_acceptance.py before freeze")
    previous_iterations = len(report["iterations"])
    verified = False
    try:
        verify_state(root, report)
        verified = True
        if args.stage == "freeze":
            report["acceptance_sha256"] = tree_hash(root / "acceptance")
            report["phase"] = "work"
        elif args.stage == "measure":
            measure(root, report)
        else:
            decide(report, args.verdict, reason)
        verify_materials(root, report)
    except (WorkflowError, OSError, ValueError, KeyboardInterrupt) as exc:
        report.update(status="error", phase="complete", error=scrub(str(exc)) or "interrupted")
        if verified and (len(report["iterations"]) > previous_iterations or args.stage == "decide"):
            report["iterations"][-1]["status"] = "error"
        checkpoint(root, report)
        raise
    if args.stage in ("measure", "decide"):
        number = len(report["iterations"])
        write_json(root / f"iteration-{number:03d}" / "report.json", report["iterations"][-1])
    checkpoint(root, report)
    return 1 if report["status"] == "failed" else 0
