"""Transport sealed evidence without importing its code or trusting paths in the report."""

import gzip
import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath

from .evidence import digest_file, require
from .gate import verify_record
from .storage import temporary


def unpack(source, root):
    # Only our relative names, regular files, directories and internal fixture links.
    # Create links last, so no member can redirect a later write.
    names, links = set(), []
    size = 0
    with gzip.open(source, "rb") as data:
        # Read one block at a time so tarfile cannot swallow bytes after its end marker.
        with tarfile.open(fileobj=data, mode="r|", bufsize=tarfile.BLOCKSIZE) as tar:
            for info in tar:
                name = PurePosixPath(info.name)
                require(name.parts and not name.is_absolute() and ".." not in name.parts
                        and "\\" not in info.name and name not in names, "unsafe or duplicate archive path")
                names.add(name)
                size += info.size
                require(0 <= info.size and size <= 2**33 and len(names) <= 100_000, "archive too large")
                path = root / name
                if info.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                elif info.isfile():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(info) as original, path.open("xb") as target:
                        shutil.copyfileobj(original, target)
                    path.chmod(0o700 if info.mode & 0o111 else 0o600)
                elif info.issym():
                    link = Path(info.linkname)
                    require(name.parts[0] == "acceptance" and not link.is_absolute()
                            and (root / "acceptance") in (path.parent / link).resolve().parents,
                            "unsafe archive link")
                    links.append((path, info.linkname))
                else:
                    raise ValueError("unsupported archive member")
        # Consume padding and validate the gzip trailer even after tar's end marker.
        while True:
            tail = data.read(65536)
            if not tail:
                break
            require(not tail.strip(b"\0"), "trailing archive data")
    for path, link in links:
        path.symlink_to(link)


def audit(source, expected=None):
    require(not source.is_symlink(), "evidence root cannot be a symbolic link")
    source = source.resolve(strict=True)
    if source.is_dir():
        return verify_record(source, expected=expected)
    require(source.is_file(), "expected an evidence directory or tar.gz file")
    with temporary("audit-") as temp:
        root = Path(temp)
        unpack(source, root)
        return verify_record(root, expected=expected)


def archive(source, destination, expected=None):
    require(source.is_dir(), "archive requires a sealed directory")
    result = audit(source, expected)
    require(not os.path.lexists(destination) and source.resolve() not in destination.resolve().parents,
            "choose a new archive outside the evidence directory")
    with temporary("archive-") as temp:
        packed = Path(temp) / "evidence.tar.gz"
        with tarfile.open(packed, "w:gz", dereference=False) as tar:
            for path in sorted(source.iterdir()):
                tar.add(path, arcname=path.name)
        require(audit(packed, result["decision_sha256"]) == result, "archive did not round-trip")
        # Exclusive creation also works across filesystems. Never overwrite an existing archive.
        with packed.open("rb") as original, destination.open("xb") as target:
            try:
                os.fchmod(target.fileno(), 0o600)
                shutil.copyfileobj(original, target)
                target.flush()
            except BaseException:
                destination.unlink()
                raise
    return dict(result, status="archived", file=str(destination.resolve()), sha256=digest_file(destination))
