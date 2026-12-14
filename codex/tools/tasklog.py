"""Local, append-only skill events and atomic state files (Python 3.9+)."""

import json
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


_CREDENTIALS = re.compile(
    r"(?i)\b(?:github_pat_|gh[pousr]_|gitcode_pat_|sk-)[a-z0-9_-]{8,}"
    r"|\bbearer\s+[a-z0-9._~+/=-]+|authorization:\s*basic\s+[a-z0-9._~+/=-]+"
    r"|(?:access_token|private_token|api_key)=[^\s&\"']+"
    r"|https?://[^/\s@]+:[^/\s@]+@"
)


def _secrets():
    secrets = {value for key, value in os.environ.items() if value and
               key.upper().endswith(("TOKEN", "PASSWORD", "API_KEY", "SECRET", "PRIVATE_KEY", "ACCESS_KEY"))}
    return sorted(secrets, key=len, reverse=True)


def redact(text, secrets=None):
    for value in _secrets() if secrets is None else secrets:
        text = text.replace(value, "[REDACTED]")
    return _CREDENTIALS.sub("[REDACTED]", text)


def run_path(parser, supplied, skill):
    if supplied is not None:
        return supplied.resolve()
    # Direct CLI invocations start in codex/tools. Reuse the gate's storage policy.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from work_agent.evidence import GateError
    from work_agent.storage import allocate
    try:
        return allocate(skill + "-", retained="writes" if skill == "repo-write" else None)
    except (GateError, OSError) as exc:
        parser.error(redact(str(exc)))


def clean(value, secrets=None):
    if secrets is None:
        secrets = _secrets()
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {redact(key, secrets): clean(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(item, secrets) for item in value]
    return value


def write_json(path, data):
    """Keep the previous checkpoint intact if validation or writing fails."""
    path = Path(path)
    content = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)
    if clean(data) != data:
        raise ValueError("refusing to persist a credential")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            tmp.write(content + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            # Persist directory entry changes before allowing a GitHub dispatch.
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def locked(run):
    """Serialize checkpoint changes. The OS releases the lock even after a crash."""
    import fcntl
    run.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (run / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def event(run, skill, stage, status, *, started=None, **details):
    """Append a safe event. A timed command outcome also replaces its small progress note."""
    run = Path(run)
    run.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    path = run / f"{skill}_{now:%Y%m%d_%H%M%S}.log"
    path = min(run.glob(f"{skill}_*.log"), default=path)
    record = {"timestamp": now.isoformat(timespec="milliseconds"), "task": run.name,
              "skill": skill, "stage": stage, "status": status, **details}
    if started is not None:
        record["duration_ms"] = round((time.monotonic() - started) * 1000, 2)
    record = clean({k: v for k, v in record.items() if v is not None})
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    if started is not None:
        write_json(run / f"{skill}.progress.json", record)
