"""Persistent handoff points for a host that owns the work and test agents."""

import json
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from .workflow import (
    WorkflowError, checkout, digest_file, digest_tree, git, invoke, pin_candidate,
    runner_files, save_feedback, scrub, write_json,
)


def add_parser(commands):
    native = commands.add_parser("native", help="coordinate host-managed work and test agents")
    stages = native.add_subparsers(dest="stage", required=True)
    for name in ("init", "freeze", "measure", "decide"):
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


def initialize(args, root):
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
        write_json(root / "report.json", report)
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


def verify_materials(root, report):
    if (digest_file(root / "spec").hex() != report["spec_sha256"]
            or runner_files(runner_command()) != report["runner_files_sha256"]):
        raise WorkflowError("specification or fixed runner changed")
    if (git(root / "base", "rev-parse", "HEAD") != report["base"]
            or git(root / "base", "status", "--porcelain", "--ignored")):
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


def decide(report, verdict, reason):
    entry = report["iterations"][-1]
    review = Path(entry["review_checkout"])
    if git(review, "rev-parse", "HEAD") != entry["candidate"] or git(review, "status", "--porcelain", "--ignored"):
        raise WorkflowError("the checkout supplied for review changed")
    if any(digest_file(Path(p)).hex() != h for p, h in entry["evidence_sha256"].items()):
        raise WorkflowError("recorded runner evidence changed")
    folder = Path(entry["directory"])
    entry["review"] = dict(candidate=entry["candidate"], verdict=verdict, reason=reason)
    write_json(folder / "review.json", entry["review"])
    feedback = folder / "feedback.txt"
    save_feedback(feedback, {"runner": entry["runner"]})
    with feedback.open("a", encoding="utf-8") as stream:
        stream.write(f"review ({verdict}): {reason}\n")
    entry["feedback"] = str(feedback)
    passed = verdict == "pass" and entry["runner"]["exit_code"] == 0
    entry["status"] = "passed" if passed else "failed"
    if passed or len(report["iterations"]) >= report["max_iterations"]:
        report.update(phase="complete", status=entry["status"])
    else:
        report["phase"] = "work"


def advance(args):
    root = args.output.resolve()
    if args.stage == "init":
        code = initialize(args, root)
        print(root / "report.json")
        return code
    with exclusive(root):
        path = root / "report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        expected = {"freeze": "prepare", "measure": "work", "decide": "review"}[args.stage]
        if report.get("mode") != "native" or report.get("phase") != expected:
            raise WorkflowError(f"{args.stage} requires native phase {expected}")
        if args.stage == "decide":
            if args.candidate != report["candidate"]:
                raise WorkflowError("review verdict must name the measured candidate")
            reason = scrub(args.reason_file.read_text(encoding="utf-8")).strip()
            if not reason:
                raise WorkflowError("supply a nonempty review reason")
        if args.stage == "freeze" and not (root / "acceptance/test_acceptance.py").is_file():
            raise WorkflowError("prepare acceptance/test_acceptance.py before freeze")
        previous_iterations = len(report["iterations"])
        try:
            verify_materials(root, report)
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
            if len(report["iterations"]) > previous_iterations or args.stage == "decide":
                report["iterations"][-1]["status"] = "error"
            raise
        finally:
            if report["iterations"]:
                last = report["iterations"][-1]
                write_json(Path(last["directory"]) / "report.json", last)
            write_json(path, report)
        print(path)
        return 1 if report["status"] == "failed" else 0
