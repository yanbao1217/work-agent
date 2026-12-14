"""Execute in disposable storage. Only live verification may authorize delivery."""

import fcntl
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .contract import read_contract, review_status
from .evidence import (
    GateError, base_environment, checkout, clean_head, digest_file, digest_tree, export_patch,
    git, invoke, record, require, scrub, write_new,
)
from .storage import allocate, temporary


FORMAT = "work-agent/2"
LOGS = ("runner.stdout", "runner.stderr", "runner.tests")
CORE = {"acceptance", "executor", "contract.json", "candidate.diff", "report.json"}
PROOF = {"completion.json", *LOGS}


def snapshots(root):
    return {"contract.json": digest_file(root / "contract.json"),
            "acceptance": digest_tree(root / "acceptance"), "executor": digest_tree(root / "executor")}


def live_inputs(out, report, candidate=None):
    repo, task = Path(report["repo"]), Path(report["task"])
    sha, base = report["candidate"], report["base"]
    require(str(out) == report["out"] and clean_head(repo) == sha, "original output path or source HEAD changed")
    if candidate is not None:
        require(clean_head(candidate, tracked_only=True) == sha, "execution copy differs from candidate")
    require(git(repo, "rev-parse", "--verify", base + "^{commit}") == base, "invalid baseline commit")
    git(repo, "merge-base", "--is-ancestor", base, sha)
    hashes = snapshots(out)
    require(hashes["contract.json"] == digest_file(task / "contract.json")
            and hashes["acceptance"] == digest_tree(task / "acceptance"), "task and recorded snapshot differ")
    installed = {p.name: digest_file(p) for p in Path(__file__).parent.glob("*.py")}
    require(installed == {p.name: digest_file(p) for p in (out / "executor").iterdir()}, "executor changed")
    require(report["python_sha256"] == digest_file(Path(sys.executable).resolve(strict=True)), "interpreter changed")
    return hashes


def receipt(out, sha):
    proof, checksum = record(out / "completion.json")
    counts = {"planned", "started", "completed", "passed", "failures", "errors", "skipped",
              "expected_failures", "unexpected_successes"}
    require(proof.keys() == counts | {"candidate", "plan_matched"} and proof["candidate"] == sha
            and type(proof["plan_matched"]) is bool
            and all(type(proof[k]) is int and proof[k] >= 0 for k in counts), "invalid completion receipt")
    complete = (proof["plan_matched"] and proof["planned"] > 0
                and proof["planned"] == proof["started"] == proof["completed"] == proof["passed"]
                and not any(proof[k] for k in ("failures", "errors", "skipped", "expected_failures", "unexpected_successes")))
    return proof["passed"], complete, checksum


def measure(report, out, repo, task, tmp):
    spec = read_contract(task)
    base, sha = spec["base"], clean_head(repo)
    report.update(base=base, candidate=sha, python_version=sys.version.split()[0],
                  python_sha256=digest_file(Path(sys.executable).resolve(strict=True)))
    git(repo, "merge-base", "--is-ancestor", base, sha)
    suite = task / "acceptance"
    original = digest_tree(suite)
    require((suite / "test_acceptance.py").is_file(), "missing acceptance/test_acceptance.py")
    shutil.copyfile(task / "contract.json", out / "contract.json")
    shutil.copytree(suite, out / "acceptance", symlinks=True)
    (out / "executor").mkdir()
    for source in Path(__file__).parent.glob("*.py"):
        shutil.copy2(source, out / "executor" / source.name)
    # Keep the durable record out of the runner's working paths, including __file__.
    inputs = tmp / "inputs"
    shutil.copytree(out, inputs, symlinks=True)
    candidate, scratch, control = tmp / "candidate", tmp / "scratch", tmp / "control"
    scratch.mkdir()
    control.mkdir()
    checkout(repo, candidate, sha)
    export_patch(repo, base, sha, out / "candidate.diff")
    hashes = live_inputs(out, report, candidate)
    patch = digest_file(out / "candidate.diff")
    require(original == hashes["acceptance"] and read_contract(out) == spec and snapshots(inputs) == hashes,
            "task changed while snapshotting")
    env = {k: v for k, v in base_environment().items() if not k.startswith("WA_")}
    env.update(WA_CANDIDATE_SHA=sha, WA_BASE_SHA=base, WA_ACCEPTANCE=str(inputs / "acceptance"),
               WA_SPEC=str(inputs / "contract.json"), TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch),
               PYTHONDONTWRITEBYTECODE="1")
    # Only redirect Python subprocess reads when cached code could shadow source.
    if ("PYTHONPYCACHEPREFIX" in env
            or any(p.suffix.lower() == ".pyc" for p in (inputs / "acceptance").rglob("*"))
            or git(candidate, "ls-files", "-z", "--cached", "--others", "--", ":(icase)*.pyc")):
        env["PYTHONPYCACHEPREFIX"] = str(control / "bytecode")
    argv = [sys.executable, "-I", "-B", "-u", str(inputs / "executor/acceptance.py"), str(control / "completion.json")]
    code, timed_out, logs = invoke(argv, candidate, env, out, report["timeout_seconds"])
    report.update(exit_code=code, timed_out=timed_out)
    require(set(tmp.iterdir()) == {candidate, scratch, control, inputs}
            and {p.name for p in inputs.iterdir()} == set(hashes) and snapshots(inputs) == hashes,
            "test modified fixed inputs or wrote outside its checkout or scratch directory")
    require({p.name for p in out.iterdir()} == (CORE - {"report.json"}) | set(logs), "test created reserved evidence")
    for name in ("completion.json", "runner.tests"):
        source = control / name
        if source.exists():
            logs[name] = digest_file(source)
            with source.open("rb") as original_file, (out / name).open("xb") as target:
                shutil.copyfileobj(original_file, target)
    require(hashes == live_inputs(out, report, candidate) and patch == digest_file(out / "candidate.diff"),
            "frozen input or candidate diff changed during testing")
    require(all(digest_file(out / name) == checksum for name, checksum in logs.items()), "runner evidence changed")
    report["sha256"] = {**hashes, "candidate.diff": patch, **logs}
    complete = False
    if "completion.json" in logs:
        report["tests_passed"], complete, _ = receipt(out, sha)
    if code or timed_out:
        return "failed"
    require(complete and set(logs) == PROOF, "zero exit without a complete, successful unittest receipt")
    return "review"


def check(args):
    repo, task = args.repo.resolve(strict=True), args.task.resolve(strict=True)
    require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo, "--repo must name the Git worktree root")
    require(args.timeout > 0, "choose a positive timeout")
    require(repo != task and repo not in task.parents and task not in repo.parents, "repo and task must be separate")
    if args.out is None:
        home = Path.home().resolve() / ".work-agent" / "runs"
        require(not any(root == home or root in home.parents for root in (repo, task)),
                "default evidence would be inside the source or task; specify --out")
        out = allocate("run-", retained="runs")
    else:
        require(not os.path.lexists(args.out), "choose a new output directory")
        out = args.out.resolve()
        require(not any(root == out or root in out.parents for root in (repo, task)),
                "evidence must be outside repo and task")
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
    start = time.monotonic()
    report = dict(format=FORMAT, status="error", repo=str(repo), task=str(task), out=str(out),
                  timeout_seconds=args.timeout, started_at=datetime.now(timezone.utc).isoformat(), tests_passed=0)
    try:
        with temporary("check-") as tmp:
            report["status"] = measure(report, out, repo, task, Path(tmp))
    except (OSError, ValueError, GateError) as exc:
        report["error"] = scrub(str(exc))
        raise GateError(f"{exc} (evidence: {out})") from exc
    finally:
        report["duration_ms"] = round((time.monotonic() - start) * 1000)
        write_new(out / "report.json", report)
    checksum = digest_file(out / "report.json")
    result = dict(status=report["status"], candidate=report["candidate"], report_sha256=checksum, out=str(out))
    if report["status"] == "review":
        write_new(out / ".pending", {"report_sha256": checksum})
    else:
        write_new(out / "decision.json", dict(status="failed", candidate=report["candidate"], report_sha256=checksum))
        result["decision_sha256"] = digest_file(out / "decision.json")
    return result


def verify(out):
    # OS lock has no stale lock file after interruption. Offline audits never lock or write.
    path = out / "report.json"
    require(not path.is_symlink() and path.is_file(), "missing or invalid report.json")
    with path.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return verify_record(out, live=True)


def verify_record(out, *, live=False, expected=None):
    report, checksum = record(out / "report.json")
    require(report.get("format") == FORMAT, "unsupported evidence format; use the original verifier for legacy runs")
    pending, decided = out / ".pending", out / "decision.json"
    earlier, seal = record(decided) if os.path.lexists(decided) else (None, None)
    require(earlier is not None or os.path.lexists(pending), "incomplete measurement or missing sealed decision")
    if not live:
        require(earlier is not None and not os.path.lexists(pending), "a sealed decision is required")
        require(expected is None or expected == seal, "unexpected decision digest")
    anchor = earlier if earlier is not None else record(pending)[0]
    require(anchor.get("report_sha256") == checksum, "report changed")
    spec = read_contract(out)
    sha = report["candidate"]
    require(report["base"] == spec["base"] and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha),
            "contract baseline or candidate invalid")
    require(type(report["exit_code"]) is int and type(report["timed_out"]) is bool
            and type(report["tests_passed"]) is int and report["tests_passed"] >= 0
            and re.fullmatch("[0-9a-f]{64}", report["python_sha256"]), "invalid measurement metadata")
    failed = report["status"] == "failed"
    decision = dict(status="failed", candidate=sha, report_sha256=checksum)
    if failed:
        require(not live and (report["exit_code"] != 0 or report["timed_out"] is True), "measurement failed")
    else:
        require(report["status"] == "review", "measurement is not eligible for review")
        require(os.path.lexists(out / "review.json"), "independent review.json is missing")
        review, review_hash = record(out / "review.json")
        decision.update(status=review_status(spec, review, sha, checksum), review_sha256=review_hash)
    if earlier is not None:
        require(earlier == decision, "review differs from the first sealed decision")

    hashes = live_inputs(out, report) if live else snapshots(out)
    hashes["candidate.diff"] = digest_file(out / "candidate.diff")
    files = {p.name for p in out.iterdir()}
    evidence = files & PROOF
    required = CORE | evidence | (set() if failed else {"review.json"})
    if earlier is not None:
        required.add("decision.json")
    if live and os.path.lexists(pending):
        required.add(".pending")
    require(files == required and {"runner.stdout", "runner.stderr"} <= evidence, "missing or unexpected evidence")
    for name in evidence - {"completion.json"}:
        hashes[name] = digest_file(out / name)
    if "completion.json" in evidence:
        passed, complete, hashes["completion.json"] = receipt(out, sha)
        require(passed == report["tests_passed"], "test count changed")
    else:
        complete = False
    require(hashes == report["sha256"], "measurement evidence no longer verifies")
    if not failed:
        require(complete and evidence == PROOF and report["exit_code"] == 0 and report["timed_out"] is False,
                "incomplete measurement")
        require(digest_file(out / "review.json") == review_hash, "review changed during verification")
    require(digest_file(out / "report.json") == checksum, "report changed during verification")
    if earlier is not None:
        require(digest_file(decided) == seal, "decision changed during verification")
    if not live:
        return dict(status="verified", verdict=decision["status"], candidate=sha, decision_sha256=seal)
    if earlier is None:
        write_new(decided, decision)
    if os.path.lexists(pending):
        pending.unlink()
    return dict(status=decision["status"], candidate=sha, decision_sha256=digest_file(decided))
