"""Persistent handoff points for a host that owns the work and test agents."""

import hashlib
import json
import os
import shutil
import stat
import sys
import time
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

from .workflow import (
    WorkflowError, checkout, digest_file, digest_tree, export_patch, git, invoke, pin_candidate,
    runner_files, scrub, write_json,
)


def add_parser(commands):
    native = commands.add_parser("native", help="coordinate host-managed work and test agents")
    stages = native.add_subparsers(dest="stage", required=True)
    for name in ("init", "freeze", "measure", "decide", "status"):
        stage = stages.add_parser(name)
        stage.add_argument("--output", type=Path, required=True)
        stage.add_argument("--brief", action="store_true", help="print only the facts needed for the next handoff")
        if name == "init":
            stage.add_argument("--repo", type=Path, required=True)
            stage.add_argument("--spec", type=Path, required=True)
            stage.add_argument("--max-iterations", type=int, default=3)
            stage.add_argument("--timeout-seconds", type=int, default=300)
        if name == "decide":
            source = stage.add_mutually_exclusive_group(required=True)
            source.add_argument("--review-file", type=Path, help="UTF-8 JSON with candidate, verdict and reason")
            source.add_argument("--candidate")
            stage.add_argument("--verdict", choices=("pass", "fail"))
            stage.add_argument("--reason-file", type=Path)


def tree_hash(path):
    return digest_tree(path, sorted(item.relative_to(path) for item in path.rglob("*")))


CHECKED_RUNNER = "acceptance_checked.py"


def runner_command(report):
    script = report.get("runner_script", "acceptance.py")
    check(script in ("acceptance.py", CHECKED_RUNNER), "unknown native acceptance runner")
    return [sys.executable, "-I", "-B", str(Path(__file__).with_name(script).resolve())]


def initialize(args, root, start):
    if min(args.max_iterations, args.timeout_seconds) < 1:
        raise WorkflowError("max-iterations and timeout-seconds must be positive")
    source = Path(git(args.repo, "rev-parse", "--show-toplevel")).resolve()
    if root == source or source in root.parents:
        raise WorkflowError("choose a new output directory outside the input repository")
    base = git(source, "rev-parse", "--verify", "HEAD^{commit}")
    spec = args.spec.resolve(strict=True)
    root.mkdir(parents=True, exist_ok=False)
    report = dict(mode="native", runner_script=CHECKED_RUNNER, phase="prepare", status="running", base=base, candidate=None,
                  iterations=[], max_iterations=args.max_iterations, timeout_seconds=args.timeout_seconds)
    try:
        shutil.copyfile(spec, root / "spec")
        checkout(source, root / "base", base)
        checkout(root / "base", root / "work", base)
        (root / "acceptance").mkdir()
        report["spec_sha256"] = digest_file(root / "spec").hex()
        report["runner_files_sha256"] = runner_files(runner_command(report))
    except (OSError, ValueError, WorkflowError) as exc:
        report.update(status="error", phase="complete", error=scrub(str(exc)))
        raise
    finally:
        checkpoint(root, report)
        stage_event(root, "init", report, start, "error" if report["status"] == "error" else "ok", report.get("error"))
    return report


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
            or runner_files(runner_command(report)) != report["runner_files_sha256"]):
        raise WorkflowError("specification or fixed runner changed")
    if not clean_at(root / "base", report["base"]):
        raise WorkflowError("baseline changed")
    if "acceptance_sha256" in report and tree_hash(root / "acceptance") != report["acceptance_sha256"]:
        raise WorkflowError("acceptance suite changed after freeze")


def patch_hash(path):
    check(stat.S_ISREG(path.lstat().st_mode), f"invalid Git patch file: {path.name}")
    return digest_file(path).hex()


def pin_patches(work, history, entry, full):
    patches = {str(full): patch_hash(full)}
    if not history or history[-1]["status"] != "failed":
        return patches
    previous = history[-1]["candidate"]  # verify_state already checked its independent review.
    try:
        git(work, "merge-base", "--is-ancestor", previous, entry["candidate"])
    except WorkflowError:
        # A fork or a replaced work clone cannot establish continuity. Keep the full review.
        return patches
    delta = full.with_name("delta.diff")
    export_patch(work, previous, entry["candidate"], delta)
    if 0 < delta.stat().st_size < full.stat().st_size:
        entry["delta_from"] = previous
        patches[str(delta)] = patch_hash(delta)
    else:
        delta.unlink()
    return patches


def completion_facts(folder, runner, evidence):
    path = folder / "completion.json"
    if runner["exit_code"] != 0:
        return {}
    check(path.is_file() and not path.is_symlink(), "successful runner missing its completion receipt")
    raw = path.read_bytes()
    receipt = json.loads(raw)
    check(isinstance(receipt, dict) and receipt.get("candidate") == runner["candidate"]
          and type(receipt.get("planned")) is int and type(receipt.get("passed")) is int
          and receipt["planned"] == receipt["passed"] > 0, "invalid acceptance completion receipt")
    progress = receipt.get("progress_sha256")
    check(isinstance(progress, str) and len(progress) == 64 and all(c in "0123456789abcdef" for c in progress),
          "invalid progress digest in completion receipt")
    evidence[str(path)] = hashlib.sha256(raw).hexdigest()
    return dict(tests_passed=receipt["passed"], stderr_is_progress=(progress == evidence[runner["stderr"]]))


def measure(root, report):
    number = len(report["iterations"]) + 1
    folder = root / f"iteration-{number:03d}"
    folder.mkdir()
    changes, candidate, review = folder / "candidate.diff", folder / "candidate", folder / "review-candidate"
    revision = pin_candidate(root / "work", report["base"], number, changes, candidate)
    entry = dict(iteration=number, candidate=revision, directory=str(folder), diff=str(changes),
                 checkout=str(candidate), review_checkout=str(review), status="measuring")
    patches = pin_patches(root / "work", report["iterations"], entry, changes)
    report["iterations"].append(entry)
    report["candidate"] = revision
    suite = folder / "acceptance"
    shutil.copytree(root / "acceptance", suite, symlinks=True)
    variables = dict(SPEC=root / "spec", BASE=root / "base", BASE_SHA=report["base"],
                     CANDIDATE=candidate, CANDIDATE_SHA=revision, ACCEPTANCE=suite, ITERATION=number)
    checked = report.get("runner_script") == CHECKED_RUNNER
    if checked:
        variables["COMPLETION"] = folder / "completion.json"
    runner = invoke("runner", runner_command(report), candidate, variables, folder, report["timeout_seconds"])
    runner["candidate"] = revision
    if "delta_from" in entry:
        runner["delta_from"] = entry["delta_from"]
    entry["runner"] = runner
    entry["results"] = str(folder / "results.json")
    evidence = {p: digest_file(Path(p)).hex() for p in (runner["stdout"], runner["stderr"])}
    try:
        if checked:
            runner.update(completion_facts(folder, runner, evidence))
    finally:
        write_json(folder / "results.json", runner)
    if runner.get("launch_error"):
        raise WorkflowError(runner["launch_error"])
    if tree_hash(suite) != report["acceptance_sha256"]:
        raise WorkflowError("runner changed acceptance materials")
    check(all(patch_hash(Path(p)) == sha for p, sha in patches.items())
          and os.path.lexists(folder / "delta.diff") == ("delta_from" in entry), "Git patch changed during measurement")
    checkout(root / "work", review, revision)
    evidence[entry["results"]] = digest_file(Path(entry["results"])).hex()
    entry["evidence_sha256"] = {**patches, **evidence}
    entry["status"] = "awaiting_review"
    report["phase"] = "review"


def check(condition, message):
    if not condition:
        raise WorkflowError(message)


def read_record(path):
    record = json.loads(path.read_text(encoding="utf-8"))
    check(isinstance(record, dict), f"invalid JSON record: {path}")
    return record


def verify_round(root, entry, number, previous, command):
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
          and result.get("argv") == command and result.get("cwd") == str(files["checkout"]),
          f"round {number}: runner result or candidate mismatch")
    stdout, stderr = folder / "runner.stdout", folder / "runner.stderr"
    check(result.get("stdout") == str(stdout) and result.get("stderr") == str(stderr), "runner log path mismatch")
    evidence = {str(p): digest_file(p).hex() for p in (files["results"], stdout, stderr)}
    facts = completion_facts(folder, result, evidence) if Path(command[-1]).name == CHECKED_RUNNER else {}
    for key in ("tests_passed", "stderr_is_progress"):
        check((key in result) == (key in facts) and type(result.get(key)) is type(facts.get(key))
              and result.get(key) == facts.get(key), "runner result differs from completion receipt")
    evidence[str(files["diff"])] = patch_hash(files["diff"])
    delta = folder / "delta.diff"
    if "delta_from" in entry or "delta_from" in result or os.path.lexists(delta):
        check(previous and previous["status"] == "failed" and previous["candidate"] == entry.get("delta_from")
              and result.get("delta_from") == previous["candidate"], "delta is not bound to the last reviewed candidate")
        git(files["review_checkout"], "merge-base", "--is-ancestor", previous["candidate"], sha)
        evidence[str(delta)] = patch_hash(delta)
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
    command = runner_command(report)
    for number, entry in enumerate(rounds, 1):
        verify_round(root, entry, number, rounds[number - 2] if number > 1 else None, command)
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


def brief(report):
    phase = report["phase"]
    handoff = {"phase": phase}
    rounds = report["iterations"]
    if rounds:
        handoff.update(candidate=report["candidate"], round=f"iteration-{len(rounds):03d}")
        if phase == "review":
            runner = rounds[-1]["runner"]
            handoff.update(runner_exit_code=runner["exit_code"], timed_out=runner["timed_out"])
            if "delta_from" in rounds[-1]:
                handoff["delta_from"] = rounds[-1]["delta_from"]
    elif phase in ("prepare", "work"):
        handoff["base"] = report["base"]
    if phase == "complete":
        handoff["status"] = report["status"]
    return handoff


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


def unique_keys(pairs):
    result = dict(pairs)
    check(len(pairs) == len(result), "duplicate key in review JSON")
    return result


def read_decision(args, candidate):
    if args.review_file is not None:
        check(args.verdict is None and args.reason_file is None, "use --review-file alone")
        decision = json.loads(args.review_file.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    else:
        check(args.verdict is not None and args.reason_file is not None,
              "supply --candidate, --verdict and --reason-file together")
        reason = args.reason_file.read_text(encoding="utf-8-sig")
        decision = dict(candidate=args.candidate, verdict=args.verdict, reason=reason)
        if reason.lstrip().startswith("{"):
            try:
                obj = json.loads(reason, object_pairs_hook=unique_keys)
            except json.JSONDecodeError:
                obj = None  # A plain-text reason may start with a code excerpt.
            if isinstance(obj, dict) and ("candidate" in obj or "verdict" in obj):
                check(obj.get("candidate") == args.candidate and obj.get("verdict") == args.verdict,
                      "structured reason conflicts with legacy arguments; check the review file")
                decision = obj
    check(isinstance(decision, dict) and set(decision) == {"candidate", "verdict", "reason"},
          "expected a JSON object with exactly candidate, verdict and reason")
    check(decision["candidate"] == candidate, "review verdict must name the measured candidate")
    check(decision["verdict"] in ("pass", "fail"), "review verdict must be pass or fail")
    reason = decision["reason"]
    check(isinstance(reason, str) and reason.strip(), "supply a nonempty review reason")
    reason.encode("utf-8")  # Reject invalid Unicode before changing stage or writing evidence.
    return decision["verdict"], scrub(reason).strip()


def abbreviated(text, limit, evidence):
    return text if len(text) <= limit else f"{text[:limit]}… [{evidence}]"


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
                return abbreviated(line, 320, "runner.stderr")
        return "See runner.stderr and runner.stdout for the failure."
    return ""


def decide(report, verdict, reason):
    entry = report["iterations"][-1]
    folder = Path(entry["directory"])
    entry["review"] = dict(candidate=entry["candidate"], verdict=verdict, reason=reason)
    write_json(folder / "review.json", entry["review"])
    feedback = folder / "feedback.txt"
    runner = entry["runner"]
    sha = entry["candidate"]
    note = abbreviated(reason.replace(sha, "[candidate]"), 600, "review.json")
    message = [f"candidate {sha}", f"runner exit {runner['exit_code']}",
               failure_hint(runner).replace(sha, "[candidate]"), f"review ({verdict}): {note}"]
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
    return report


def advance(args):
    root = args.output.resolve()
    start = time.perf_counter()
    code = 0
    if args.stage == "init":
        report = initialize(args, root, start)
    elif args.stage == "status":
        report = status(root)
    else:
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
    if args.brief or args.stage == "status":
        payload = brief(report) if args.brief else summary(report)
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(root / "report.json")
    return code


def advance_stage(args, root, report):
    expected = {"freeze": "prepare", "measure": "work", "decide": "review"}[args.stage]
    check(report.get("mode") == "native" and report.get("phase") == expected,
          f"{args.stage} requires native phase {expected}")
    if args.stage == "decide":
        verdict, reason = read_decision(args, report["candidate"])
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
            decide(report, verdict, reason)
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
