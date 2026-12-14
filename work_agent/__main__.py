"""Measure a candidate, authorize live delivery, or audit sealed evidence."""

import argparse
import json
import sys
import tarfile
import zlib
from pathlib import Path

from .archive import archive, audit
from .gate import check, verify
from .evidence import GateError, scrub
from .storage import workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("workspace", help="create a private task and work copy in /tmp/work-agent")
    measure = commands.add_parser("check", help="test a clean Git HEAD and persist evidence")
    for command in (init, measure):
        command.add_argument("--repo", type=Path, required=True)
    measure.add_argument("--task", type=Path, required=True)
    measure.add_argument("--timeout", type=int, default=300)
    measure.add_argument("--out", type=Path, help="new evidence directory (default: ~/.work-agent/runs/<id>)")
    review = commands.add_parser("verify", help="check live delivery or audit a sealed record")
    review.add_argument("--offline", action="store_true", help="read-only historical audit, never authorizes delivery")
    pack = commands.add_parser("archive", help="export a sealed run to a new tar.gz file")
    pack.add_argument("--file", type=Path, required=True)
    for command in (review, pack):
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--decision-sha256", help="independent digest from original verification")
    args = parser.parse_args()
    try:
        if args.action == "workspace":
            result = workspace(args.repo)
        elif args.action == "check":
            result = check(args)
        elif args.action == "archive":
            result = archive(args.out, args.file, args.decision_sha256)
        elif args.offline:
            result = audit(args.out, args.decision_sha256)
        else:
            if args.decision_sha256:
                parser.error("--decision-sha256 is for offline verification or archive only")
            result = verify(args.out.resolve(strict=True))
        print(json.dumps(result, separators=(",", ":")))
        return 1 if result.get("status") == "failed" else 0
    except (KeyError, TypeError):
        print("work-agent: invalid or incomplete evidence record", file=sys.stderr)
        return 2
    except (OSError, ValueError, GateError, tarfile.TarError, EOFError, zlib.error, RecursionError) as exc:
        print("work-agent: " + scrub(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
