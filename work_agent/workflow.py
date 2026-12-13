"""Local work/test orchestration. Configured commands run as the current user."""

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class WorkflowError(Exception):
    """An infrastructure or input error prevented a verdict."""


def write_json(path, data):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def credential_pattern():
    values = {value.encode() for key, value in os.environ.items() if value and
              key.upper().endswith(("TOKEN", "PASSWORD", "API_KEY", "SECRET", "PRIVATE_KEY", "ACCESS_KEY"))}
    if values:
        return re.compile(b"|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))), max(map(len, values))
    return None, 0


def scrub(text):
    pattern, _ = credential_pattern()
    if pattern is None:
        return text
    return pattern.sub(b"[REDACTED]", text.encode(errors="replace")).decode(errors="replace")


def copy_log(pipe, path, pattern, overlap):
    # Retain enough of each chunk to catch a credential split across pipe reads.
    with pipe, path.open("wb") as destination:
        if pattern is None:
            shutil.copyfileobj(pipe, destination)
            return
        pending = b""
        while True:
            chunk = pipe.read(65536)
            data = pending + chunk
            boundary = max(0, len(data) - overlap) if chunk else len(data)
            start = 0
            for match in pattern.finditer(data):
                if match.start() >= boundary:
                    break
                destination.write(data[start:match.start()])
                destination.write(b"[REDACTED]")
                start = match.end()
            boundary = max(start, boundary)
            destination.write(data[start:boundary])
            if not chunk:
                return
            pending = data[boundary:]


def read_config(path):
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise WorkflowError("config must be a JSON object")
    for key in ("work_command", "test_command", "runner_command", "review_command"):
        if key == "review_command" and key not in config:
            continue
        args = config.get(key)
        if not isinstance(args, list) or not args or not all(
            isinstance(arg, str) and "\0" not in arg for arg in args
        ) or not args[0]:
            raise WorkflowError(f"{key} must be a nonempty command argument array")
        config[key] = [arg.replace("{config_dir}", str(path.parent)) for arg in args]
    for key, default in (("max_iterations", 3), ("timeout_seconds", 300)):
        value = config.setdefault(key, default)
        if type(value) is not int or value < 1:
            raise WorkflowError(f"{key} must be a positive integer")
    return config


def base_environment():
    # An inherited Git index or worktree override could target the user's checkout.
    env = os.environ.copy()
    for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
        "GIT_QUARANTINE_PATH", "GIT_SHALLOW_FILE",
    ):
        env.pop(key, None)
    return env


def git(directory, *args, output=None):
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(directory), *map(str, args)]
    result = subprocess.run(
        command, env=base_environment(), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if output is None else output, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise WorkflowError(result.stderr.decode(errors="replace").strip() or "Git command failed")
    if output is None:
        return result.stdout.decode(errors="surrogateescape").strip()


def checkout(source, destination, revision):
    # --no-local creates independent object files; no writable origin is retained.
    git(destination.parent, "clone", "--quiet", "--no-local", "--no-checkout", "--", source, destination)
    git(destination, "checkout", "--quiet", "--detach", revision)
    git(destination, "remote", "remove", "origin")


def snapshot(directory, number):
    git(directory, "add", "--all")
    git(directory, "-c", "user.name=work-agent", "-c", "user.email=work-agent@localhost",
        "-c", "commit.gpgSign=false", "commit", "--quiet", "--allow-empty", "-m", f"Candidate {number}")
    return git(directory, "rev-parse", "HEAD")


def export_patch(repo, before, after, path):
    with path.open("wb") as diff:
        git(repo, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
            "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/", before, after, "--", output=diff)


def pin_candidate(work, base, number, changes, candidate):
    revision = snapshot(work, number)
    git(work, "merge-base", "--is-ancestor", base, revision)
    export_patch(work, base, revision, changes)
    checkout(work, candidate, revision)
    return revision


def invoke(stage, argv, cwd, variables, artifacts, timeout):
    stdout = artifacts / (stage + ".stdout")
    stderr = artifacts / (stage + ".stderr")
    data = {"argv": [scrub(arg) for arg in argv], "cwd": str(cwd),
            "stdout": str(stdout), "stderr": str(stderr), "timed_out": False}
    env = base_environment()
    env.update({"WA_" + key: str(value) for key, value in variables.items()})
    # Commands may import baseline Python modules. Keep bytecode out of the checkout by default.
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    pattern, overlap = credential_pattern()
    try:
        child = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=(os.name == "posix"),
        )
    except OSError as exc:
        data.update(exit_code=None, launch_error=scrub(str(exc)))
        stdout.touch()
        stderr.write_text(data["launch_error"] + "\n", encoding="utf-8")
        return data
    with ThreadPoolExecutor(max_workers=2) as pool:
        copies = [pool.submit(copy_log, pipe, path, pattern, overlap)
                  for pipe, path in ((child.stdout, stdout), (child.stderr, stderr))]
        try:
            data["exit_code"] = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            data.update(exit_code=124, timed_out=True)
        finally:
            # Agents occasionally leave helpers holding inherited pipe handles after exit.
            if os.name == "posix":
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif child.poll() is None:
                child.kill()
            child.wait()
        for copy in copies:
            copy.result()
    return data


def require_success(stage, result):
    if result.get("launch_error"):
        raise WorkflowError(f"{stage}: {result['launch_error']}")
    if result["exit_code"]:
        raise WorkflowError(f"{stage} exited {result['exit_code']} (see {result['stderr']})")


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            digest.update(chunk)
    return digest.digest()


def digest_tree(root, names):
    digest = hashlib.sha256()
    for name in names:
        path = root / name
        mode = path.lstat().st_mode
        encoded = os.fsencode(name)
        digest.update(len(encoded).to_bytes(8, "big") + encoded + mode.to_bytes(4, "big"))
        if stat.S_ISREG(mode):
            digest.update(digest_file(path))
        elif stat.S_ISLNK(mode):
            target = os.readlink(path)
            if Path(target).is_absolute() or root not in path.resolve(strict=True).parents:
                raise WorkflowError(f"acceptance link must refer to a file inside the snapshot: {name}")
            digest.update(hashlib.sha256(os.fsencode(target)).digest())
        elif not stat.S_ISDIR(mode):
            raise WorkflowError(f"unsupported acceptance file type: {name}")
    return digest.hexdigest()


def runner_files(argv):
    # Executable selected via PATH and absolute file arguments are fixed external inputs.
    # Relative candidate files and imports are part of the caller's command/toolchain.
    executable = shutil.which(argv[0]) if os.sep not in argv[0] else argv[0]
    paths = [Path(arg) for arg in (executable, *argv[1:]) if arg and Path(arg).is_absolute()]
    return {str(path): digest_file(path).hex() for path in paths if path.is_file()}


def restore_acceptance(template, destination):
    if destination.is_symlink():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(template, destination, symlinks=True)


def save_feedback(path, results):
    # Preserve full command evidence in per-stage files; feedback is available to the next worker.
    with path.open("wb") as target:
        for stage, result in results.items():
            header = f"{stage}: exit {result['exit_code']}\ncommand: {json.dumps(result['argv'])}\n"
            target.write(header.encode())
            if result.get("timed_out"):
                target.write(b"command timed out\n")
            for stream in ("stdout", "stderr"):
                target.write((stream + ":\n").encode())
                with Path(result[stream]).open("rb") as source:
                    shutil.copyfileobj(source, target)
                target.write(b"\n")


def execute(repo, config_path, config, spec_path, output, report):
    base = report["base"]
    work = output / "work"
    baseline = output / "base"
    acceptance = output / "acceptance"
    template = output / "acceptance-snapshot"
    spec = output / "spec"
    feedback = output / "initial-feedback.txt"
    feedback.touch()
    shutil.copyfile(spec_path, spec)
    report["spec_sha256"] = digest_file(spec).hex()
    report["runner_files_sha256"] = runner_files(config["runner_command"])
    checkout(repo, baseline, base)
    checkout(baseline, work, base)
    acceptance.mkdir()
    prepare = output / "prepare"
    prepare.mkdir()
    common = dict(
        SPEC=spec, ACCEPTANCE=acceptance, BASE=baseline, BASE_SHA=base,
        CANDIDATE="", CANDIDATE_SHA="", FEEDBACK=feedback,
        DIFF="", RESULTS="", ITERATION=0, CONFIG_DIR=config_path.parent,
    )
    timeout = config["timeout_seconds"]
    report["prepare"] = invoke("test", config["test_command"], acceptance, common, prepare, timeout)
    require_success("test", report["prepare"])
    names = sorted(path.relative_to(acceptance) for path in acceptance.rglob("*"))
    report["acceptance_sha256"] = digest_tree(acceptance, names)
    shutil.copytree(acceptance, template, symlinks=True)

    def verify_inputs():
        if digest_file(spec).hex() != report["spec_sha256"]:
            raise WorkflowError("the frozen task specification changed")
        template_names = sorted(path.relative_to(template) for path in template.rglob("*"))
        if digest_tree(template, template_names) != report["acceptance_sha256"]:
            raise WorkflowError("the frozen acceptance snapshot changed")
        if runner_files(config["runner_command"]) != report["runner_files_sha256"]:
            raise WorkflowError("the runner executable or a fixed command argument file changed")
        if git(baseline, "rev-parse", "HEAD") != base or git(baseline, "status", "--porcelain", "--ignored"):
            raise WorkflowError("the baseline checkout changed")

    verify_inputs()
    for number in range(1, config["max_iterations"] + 1):
        artifacts = output / f"iteration-{number:03d}"
        artifacts.mkdir()
        entry = {"iteration": number, "status": "error", "directory": str(artifacts)}
        report["iterations"].append(entry)
        changes = artifacts / "candidate.diff"
        results = artifacts / "results.json"
        candidate = artifacts / "candidate"
        variables = dict(common, ITERATION=number, FEEDBACK=feedback, CANDIDATE=work,
                         DIFF=changes, RESULTS=results)
        try:
            entry["work"] = invoke("work", config["work_command"], work, dict(variables, ACCEPTANCE=""), artifacts, timeout)
            require_success("work", entry["work"])
            verify_inputs()
            revision = pin_candidate(work, base, number, changes, candidate)
            entry.update(candidate=revision, diff=str(changes), checkout=str(candidate))
            report["candidate"] = revision
            restore_acceptance(template, acceptance)
            variables.update(CANDIDATE=candidate, CANDIDATE_SHA=revision)
            runner = invoke("runner", config["runner_command"], candidate, variables, artifacts, timeout)
            runner["candidate"] = revision
            entry["runner"] = runner
            write_json(results, runner)
            if runner.get("launch_error"):
                raise WorkflowError(f"runner: {runner['launch_error']}")
            if digest_tree(acceptance, names) != report["acceptance_sha256"]:
                raise WorkflowError("runner changed a prepared acceptance file")
            evidence = {"runner": runner}
            if "review_command" in config:
                # Review the same commit in a pristine checkout even after a build modifies its cwd.
                review_checkout = artifacts / "review-candidate"
                checkout(work, review_checkout, revision)
                verify_inputs()
                restore_acceptance(template, acceptance)
                review = invoke("review", config["review_command"], acceptance,
                                dict(variables, CANDIDATE=review_checkout), artifacts, timeout)
                entry["review"] = review
                if review.get("launch_error"):
                    raise WorkflowError(f"review: {review['launch_error']}")
                if digest_tree(acceptance, names) != report["acceptance_sha256"]:
                    raise WorkflowError("review changed a prepared acceptance file")
                evidence["review"] = review
            verify_inputs()
            feedback = artifacts / "feedback.txt"
            save_feedback(feedback, evidence)
            entry["feedback"] = str(feedback)
            passed = all(item["exit_code"] == 0 for item in evidence.values())
            entry["status"] = "passed" if passed else "failed"
        except (WorkflowError, OSError, ValueError) as exc:
            entry["error"] = scrub(str(exc))
            raise
        finally:
            write_json(artifacts / "report.json", entry)
        if passed:
            return "passed"
    return "failed"


def run(repo, config_path, spec_path, output):
    repo = repo.resolve(strict=True)
    repo = Path(git(repo, "rev-parse", "--show-toplevel")).resolve(strict=True)
    output = output.resolve()
    if output == repo or repo in output.parents:
        raise WorkflowError("output must be outside the input repository")
    output.mkdir(parents=True, exist_ok=False)
    report = {"status": "error", "candidate": None, "iterations": []}
    try:
        config_path = config_path.resolve(strict=True)
        spec_path = spec_path.resolve(strict=True)
        report["config_sha256"] = digest_file(config_path).hex()
        config = read_config(config_path)
        report["base"] = git(repo, "rev-parse", "--verify", "HEAD^{commit}")
        report["status"] = execute(repo, config_path, config, spec_path, output, report)
    except (WorkflowError, OSError, ValueError) as exc:
        report["error"] = scrub(str(exc))
        print(f"work-agent: {report['error']}", file=sys.stderr)
    except KeyboardInterrupt:
        report["error"] = "interrupted"
    finally:
        write_json(output / "report.json", report)
    print(output / "report.json")
    return {"passed": 0, "failed": 1, "error": 2}[report["status"]]
