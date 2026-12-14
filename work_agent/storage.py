"""Private directories for disposable workspaces and retained acceptance evidence."""

import os
from datetime import datetime
from pathlib import Path
import shutil
import stat
import tempfile

from .evidence import checkout, clean_head, require


_TEMP_ROOT = Path("/tmp").resolve(strict=True) / "work-agent"


def _private_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        require(info.st_uid == os.getuid(), f"directory belongs to another user: {path}")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(descriptor, 0o700)
    finally:
        os.close(descriptor)
    return path


def temporary_root():
    # /tmp itself is an OS-managed alias on macOS. Never follow a work-agent link.
    return _private_directory(_TEMP_ROOT)


def retained_root(name):
    require(name in {"runs", "writes"}, "unknown evidence directory")
    app = _private_directory(Path.home().resolve(strict=True) / ".work-agent")
    return _private_directory(app / name)


def _options(prefix, directory):
    require("/" not in prefix and "\x00" not in prefix, "temporary directory prefix must be a single name")
    return dict(dir=directory, prefix=prefix, suffix=datetime.now().strftime("_%Y%m%d_%H%M%S"))


def temporary(prefix):
    return tempfile.TemporaryDirectory(**_options(prefix, temporary_root()))


def allocate(prefix, *, retained=None):
    parent = temporary_root() if retained is None else retained_root(retained)
    return Path(tempfile.mkdtemp(**_options(prefix, parent)))


def workspace(repo: Path):
    repo = repo.resolve(strict=True)
    base = clean_head(repo)
    require(repo != _TEMP_ROOT and repo not in _TEMP_ROOT.parents, "workspace would be inside the source repository")
    root = allocate("task-")
    work, task, scratch = root / "work", root / "task", root / "scratch"
    try:
        for directory in (work, task, task / "acceptance", scratch):
            directory.mkdir(mode=0o700)
        checkout(repo, work, base)
        require(clean_head(work) == base == clean_head(repo), "repository changed during workspace creation")
    except BaseException:
        # Only this call owns the freshly allocated directory.
        shutil.rmtree(root)
        raise
    return dict(root=str(root), work=str(work), task=str(task), scratch=str(scratch), base=base)
