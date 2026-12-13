"""Command line entry point for python -m work_agent."""

import argparse
import sys
from pathlib import Path

from . import native
from .workflow import WorkflowError, run


def main():
    parser = argparse.ArgumentParser(description="Implement and independently verify a Git candidate.")
    subcommands = parser.add_subparsers(dest="command", required=True)
    command = subcommands.add_parser("run", help="start a new run")
    for name, help_text in (
        ("repo", "local Git worktree; the committed HEAD is the starting revision"),
        ("spec", "shared task specification"),
        ("config", "JSON command configuration"),
        ("output", "new artifact directory outside the repository"),
    ):
        command.add_argument("--" + name, required=True, type=Path, help=help_text)
    native.add_parser(subcommands)
    args = parser.parse_args()
    try:
        if args.command == "native":
            return native.advance(args)
        return run(args.repo, args.config, args.spec, args.output)
    except (WorkflowError, OSError, ValueError) as exc:
        print(f"work-agent: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
