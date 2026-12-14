"""Measure an immutable candidate and bind the first valid independent review."""

import os
import shutil
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .contract import read_contract, review_status
from .evidence import (
    GateError, base_environment, checkout, digest_file, digest_tree, export_patch,
    git, invoke, record, require, scrub, write_new,
)


def clean_head(repo, *, tracked_only=False):
    require(not git(repo, "status", "--porcelain", "--ignore-submodules=none",
                    "--untracked-files=no" if tracked_only else "--untracked-files=all"),
            "candidate checkout changed tracked files" if tracked_only else "source repository is dirty")
    root, sha = git(repo, "rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}").rsplit("\n", 1)
    require(repo.resolve(strict=True) == repo == Path(root).resolve(), "expected a Git worktree at " + str(repo))
    return sha


def fixed_inputs(out, repo, task, sha, base):
    require(clean_head(repo) == clean_head(out / "candidate", tracked_only=True) == sha,
            "source or measured checkout differs from candidate")
    require(git(repo, "rev-parse", "--verify", base + "^{commit}") == base, "invalid baseline commit")
    git(repo, "merge-base", "--is-ancestor", base, sha)
    hashes = {"contract.json": digest_file(out / "contract.json"), "acceptance": digest_tree(out / "acceptance"),
              "candidate.diff": digest_file(out / "candidate.diff")}
    require(hashes["contract.json"] == digest_file(task / "contract.json")
            and hashes["acceptance"] == digest_tree(task / "acceptance"), "task and recorded snapshot differ")
    module = Path(__file__).parent
    for path in sorted(module.glob("*.py")):
        hashes["work_agent/" + path.name] = digest_file(path)
    hashes["python"] = digest_file(Path(sys.executable).resolve(strict=True))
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


def measure(report, out, repo, task, timeout):
    spec = read_contract(task)
    base = spec["base"]
    sha = clean_head(repo)
    report.update(base=base, candidate=sha)
    git(repo, "merge-base", "--is-ancestor", base, sha)
    suite = task / "acceptance"
    # Pin external inputs before copying. No acceptance links may escape the source tree.
    original_suite = digest_tree(suite)
    require((suite / "test_acceptance.py").is_file(), "missing acceptance/test_acceptance.py")
    shutil.copyfile(task / "contract.json", out / "contract.json")
    shutil.copytree(suite, out / "acceptance", symlinks=True)
    checkout(repo, out / "candidate", sha)
    export_patch(repo, base, sha, out / "candidate.diff")
    hashes = fixed_inputs(out, repo, task, sha, base)
    require(original_suite == hashes["acceptance"] and read_contract(out) == spec, "task changed while snapshotting")
    env = {k: v for k, v in base_environment().items() if not k.startswith("WA_")}
    env.update(WA_CANDIDATE_SHA=sha, WA_BASE_SHA=base, WA_ACCEPTANCE=str(out / "acceptance"),
               WA_SPEC=str(out / "contract.json"))
    # The fixed harness writes separately from the candidate's stdout/stderr and from public artifacts.
    with tempfile.TemporaryDirectory(prefix="gate-", suffix=datetime.now().strftime("_%Y%m%d_%H%M%S")) as tmp:
        control = Path(tmp) / "completion.json"
        # -B suppresses writes only. Protect Python child commands against stale bytecode,
        # but keep their standard-library cache on clean snapshots.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if ("PYTHONPYCACHEPREFIX" in env
                or any(p.suffix.lower() == ".pyc" for p in (out / "acceptance").rglob("*"))
                or git(out / "candidate", "ls-files", "-z", "--cached", "--others", "--", ":(icase)*.pyc")):
            env["PYTHONPYCACHEPREFIX"] = str(Path(tmp) / "bytecode")
        argv = [sys.executable, "-I", "-B", "-u", str(Path(__file__).with_name("acceptance.py")), str(control)]
        code, timed_out, logs = invoke(argv, out / "candidate", env, out, timeout)
        report.update(exit_code=code, timed_out=timed_out)
        require(not any(os.path.lexists(out / name) for name in
                        ("completion.json", "runner.tests", "review.json", "decision.json", ".pending", "report.json")),
                "test created a reserved evidence file")
        for path in (control, control.with_name("runner.tests")):
            if path.exists():
                require(stat.S_ISREG(path.lstat().st_mode), "invalid runner control file")
                with path.open("rb") as original, (out / path.name).open("xb") as target:
                    shutil.copyfileobj(original, target)
    require(hashes == fixed_inputs(out, repo, task, sha, base), "frozen input or candidate diff changed during testing")
    require(all(digest_file(out / name) == checksum for name, checksum in logs.items()), "runner log changed")
    hashes.update(logs)
    if (out / "runner.tests").exists():
        hashes["runner.tests"] = digest_file(out / "runner.tests")
    complete = False
    if (out / "completion.json").exists():
        report["tests_passed"], complete, hashes["completion.json"] = receipt(out, sha)
    report["sha256"] = hashes
    if code or timed_out:
        return "failed"
    require(complete and "runner.tests" in hashes, "zero exit without a complete, successful unittest receipt")
    return "review"


def check(args):
    repo = args.repo.resolve(strict=True)
    require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo, "--repo must name the Git worktree root")
    task, out = args.task.resolve(strict=True), args.out.resolve()
    for a, b in ((repo, task), (repo, out), (task, out)):
        require(a != b and a not in b.parents and b not in a.parents, "repo, task and out must be separate directories")
    require(args.timeout > 0 and not os.path.lexists(args.out), "choose a positive timeout and a new output directory")
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    report = dict(status="error", repo=str(repo), task=str(task), out=str(out), timeout_seconds=args.timeout,
                  started_at=datetime.now(timezone.utc).isoformat(), tests_passed=0)
    try:
        report["status"] = measure(report, out, repo, task, args.timeout)
    except (OSError, ValueError, GateError) as exc:
        report["error"] = scrub(str(exc))
        raise
    finally:
        report["duration_ms"] = round((time.monotonic() - start) * 1000)
        write_new(out / "report.json", report)
    checksum = digest_file(out / "report.json")
    if report["status"] == "review":
        write_new(out / ".pending", {"report_sha256": checksum})
    return dict(status=report["status"], candidate=report["candidate"], report_sha256=checksum)


def verify(out):
    lock = out / ".verify-lock"
    try:
        handle = lock.open("x")
    except FileExistsError:
        raise GateError("verification is active or interrupted; inspect .verify-lock") from None
    with handle:
        try:
            return verify_locked(out)
        finally:
            lock.unlink()


def verify_locked(out):
    report, checksum = record(out / "report.json")
    pending, decided = out / ".pending", out / "decision.json"
    require(report.get("status") == "review", "measurement is not eligible for approval; inspect report.json and runner.stderr")
    require(os.path.lexists(decided) or os.path.lexists(pending), "incomplete measurement or missing sealed decision")
    earlier = record(decided)[0] if os.path.lexists(decided) else None
    anchor = earlier if earlier is not None else record(pending)[0]
    require(anchor.get("report_sha256") == checksum and report.get("out") == str(out), "report or output path changed")
    # Reject missing, stale or malformed reviews before any Git or large file reads.
    review_path = out / "review.json"
    require(os.path.lexists(review_path), "independent review.json is missing")
    review, review_hash = record(review_path)
    repo, task = Path(report["repo"]), Path(report["task"])
    spec = read_contract(task)
    sha = report["candidate"]
    require(report["base"] == spec["base"], "contract baseline changed")
    status = review_status(spec, review, sha, checksum)
    decision = dict(status=status, candidate=sha, report_sha256=checksum, review_sha256=review_hash)
    if earlier is not None:
        require(earlier == decision, "review differs from the first sealed decision")
    hashes = fixed_inputs(out, repo, task, sha, spec["base"])
    passed, complete, hashes["completion.json"] = receipt(out, sha)
    for name in ("runner.stdout", "runner.stderr", "runner.tests"):
        hashes[name] = digest_file(out / name)
    require(hashes == report["sha256"] and complete and report["tests_passed"] == passed
            and report["exit_code"] == 0 and report["timed_out"] is False, "measurement evidence no longer verifies")
    require(digest_file(review_path) == review_hash, "review changed during verification")
    if earlier is None:
        write_new(decided, decision)
    # Removing the pending token prevents deleting a decision and supplying a second review.
    if os.path.lexists(pending):
        pending.unlink()
    return dict(status=status, candidate=sha)
