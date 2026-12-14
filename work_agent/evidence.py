"""Local Git snapshots, integrity checks and redacted subprocess output."""

import hashlib
import json
import os
import re
import select
import signal
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class GateError(Exception):
    """An infrastructure or input error prevented a verdict."""


def require(ok, message):
    if not ok:
        raise GateError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def record(path):
    require(stat.S_ISREG(path.lstat().st_mode), f"expected a regular JSON file: {path.name}")
    raw = path.read_bytes()
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(obj, dict), f"expected a JSON object: {path.name}")
    return obj, hashlib.sha256(raw).hexdigest()


def write_new(path, value):
    with path.open("x", encoding="utf-8") as target:
        json.dump(value, target, indent=2)
        target.write("\n")


def credential_pattern():
    values = {value.encode() for key, value in os.environ.items() if value and
              key.upper().endswith(("TOKEN", "PASSWORD", "API_KEY", "SECRET", "PRIVATE_KEY", "ACCESS_KEY"))}
    github = rb"(?:gh[pousr]_[A-Za-z0-9]{20,128}|github_pat_[A-Za-z0-9_]{20,200})"
    patterns = [re.escape(v) for v in sorted(values, key=len, reverse=True)] + [github]
    return re.compile(b"|".join(patterns)), max([220] + [len(v) for v in values])


def scrub(text):
    pattern, _ = credential_pattern()
    return pattern.sub(b"[REDACTED]", text.encode(errors="replace")).decode(errors="replace")


def copy_log(pipe, destination, pattern, overlap, deadline):
    # Retain enough of each chunk to catch a credential split across pipe reads.
    digest = hashlib.sha256()

    def emit(data):
        destination.write(data)
        digest.update(data)

    with pipe:
        pending = b""
        while True:
            # A detached grandchild may keep the pipe open after the runner exits.
            left = deadline - time.monotonic()
            expired = os.name == "posix" and (left <= 0 or not select.select([pipe], [], [], left)[0])
            chunk = b"" if expired else pipe.read1(65536)
            data = pending + chunk
            boundary = max(0, len(data) - overlap) if chunk else len(data)
            start = 0
            for match in pattern.finditer(data):
                if match.start() >= boundary:
                    break
                emit(data[start:match.start()])
                emit(b"[REDACTED]")
                start = match.end()
            boundary = max(start, boundary)
            emit(data[start:boundary])
            if not chunk:
                return digest.hexdigest(), expired
            pending = data[boundary:]


def base_environment():
    # An inherited Git index or worktree override could target the user's checkout.
    env = os.environ.copy()
    for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
        "GIT_QUARANTINE_PATH", "GIT_SHALLOW_FILE", "GIT_REPLACE_REF_BASE",
    ):
        env.pop(key, None)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git(directory, *args, output=None):
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(directory), *map(str, args)]
    result = subprocess.run(
        command, env=base_environment(), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if output is None else output, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise GateError(result.stderr.decode(errors="replace").strip() or "Git command failed")
    if output is None:
        return result.stdout.decode(errors="surrogateescape").strip()


def checkout(source, destination, revision):
    # --no-local creates independent object files; no writable origin is retained.
    git(destination.parent, "clone", "--quiet", "--no-local", "--no-checkout", "--single-branch",
        "--", source, destination)
    git(destination, "checkout", "--quiet", "--detach", revision)
    git(destination, "remote", "remove", "origin")


def clean_head(repo, *, tracked_only=False):
    require(not git(repo, "status", "--porcelain", "--ignore-submodules=none",
                    "--untracked-files=no" if tracked_only else "--untracked-files=all"),
            "candidate checkout changed tracked files" if tracked_only else "source repository is dirty")
    root, sha = git(repo, "rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}").rsplit("\n", 1)
    require(repo.resolve(strict=True) == repo == Path(root).resolve(), "expected a Git worktree at " + str(repo))
    return sha


def export_patch(repo, before, after, path):
    with path.open("xb") as diff:
        git(repo, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
            "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/", before, after, "--", output=diff)


def digest_file(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise GateError(f"expected a regular file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_tree(root):
    digest = hashlib.sha256()
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise GateError(f"expected an acceptance directory: {root}")
    for name in sorted(p.relative_to(root) for p in root.rglob("*")):
        path = root / name
        mode = path.lstat().st_mode
        encoded = os.fsencode(name)
        # Copies may be read-only or have a different umask. Preserve type and executable semantics.
        kind = stat.S_IFMT(mode) | (int(bool(mode & 0o111)) if stat.S_ISREG(mode) else 0)
        digest.update(len(encoded).to_bytes(8, "big") + encoded + kind.to_bytes(4, "big"))
        if stat.S_ISREG(mode):
            digest.update(bytes.fromhex(digest_file(path)))
        elif stat.S_ISLNK(mode):
            target = os.readlink(path)
            try:
                destination = path.resolve(strict=True)
            except RuntimeError:
                raise GateError(f"cyclic acceptance link: {name}") from None
            if Path(target).is_absolute() or root not in destination.parents:
                raise GateError(f"acceptance link must refer to a file inside the snapshot: {name}")
            digest.update(hashlib.sha256(os.fsencode(target)).digest())
        elif not stat.S_ISDIR(mode):
            raise GateError(f"unsupported acceptance file type: {name}")
    return digest.hexdigest()


def invoke(argv, cwd, env, out, timeout):
    pattern, overlap = credential_pattern()
    deadline = time.monotonic() + timeout
    with (out / "runner.stdout").open("xb") as stdout, (out / "runner.stderr").open("xb") as stderr:
        with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=(os.name == "posix")) as child:
            with ThreadPoolExecutor(max_workers=2) as pool:
                logs = [pool.submit(copy_log, pipe, target, pattern, overlap, deadline)
                        for pipe, target in ((child.stdout, stdout), (child.stderr, stderr))]
                try:
                    code, timed_out = child.wait(timeout=max(0, deadline - time.monotonic())), False
                except subprocess.TimeoutExpired:
                    code, timed_out = 124, True
                finally:
                    if os.name == "posix":
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    elif child.poll() is None:
                        child.kill()
                    child.wait()
                checksums = {}
                for name, log in zip(("runner.stdout", "runner.stderr"), logs):
                    checksums[name], expired = log.result()
                    timed_out |= expired
    return 124 if timed_out else code, timed_out, checksums
