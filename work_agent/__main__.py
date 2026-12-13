"""Run or verify an independent acceptance measurement."""

import argparse
import json
import sys
from pathlib import Path

from .gate import check, verify
from .evidence import GateError, scrub


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    measure = commands.add_parser("check", help="test a clean Git HEAD against an external task contract")
    measure.add_argument("--repo", type=Path, required=True)
    measure.add_argument("--task", type=Path, required=True)
    measure.add_argument("--timeout", type=int, default=300)
    for command in (measure, commands.add_parser("verify", help="verify evidence and seal an independent review")):
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = check(args) if args.action == "check" else verify(args.out.resolve(strict=True))
        print(json.dumps(result, separators=(",", ":")))
        return 0 if result["status"] in ("review", "passed") else 1
    except (KeyError, TypeError):
        print("work-agent: invalid or incomplete evidence record", file=sys.stderr)
        return 2
    except (OSError, ValueError, GateError) as exc:
        print("work-agent: " + scrub(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
