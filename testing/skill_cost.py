"""Compare checked-in instructions with local files. This does not measure billing."""

import argparse
import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
ROUTER = "codex/AGENTS.md"
ENTRIES = {name: f"codex/.agents/skills/{name}/SKILL.md" for name in ("pr-explain", "repo-write")}


def measure(read, count):
    router = count(read(ROUTER))
    metrics = {"router": router}
    for name, path in ENTRIES.items():
        metrics[name] = count(read(path))
        metrics["router+" + name] = router + metrics[name]
    # Older revisions kept the entire developer workflow in AGENTS.md.
    native = "codex/native.md"
    metrics["development"] = router + (count(read(native)) if "(native.md)" in read(ROUTER) else 0)
    for role in ("work", "test"):
        metrics[role] = count(read(f"codex/.codex/agents/{role}.toml"))
    metrics["coordination"] = metrics["development"] + metrics["work"] + metrics["test"]
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Git revision to compare to the working directory")
    parser.add_argument("--tokens", action="store_true", help="optional tiktoken o200k_base instead of characters")
    args = parser.parse_args()
    count = len
    if args.tokens:
        import tiktoken
        encoding = tiktoken.get_encoding("o200k_base")
        count = lambda text: len(encoding.encode_ordinary(text))

    def git(*cmd):
        return subprocess.check_output(["git", "-C", str(ROOT), *cmd]).decode("utf-8")

    base = git("rev-parse", "--verify", "--end-of-options", args.base + "^{commit}").strip()
    before = measure(lambda path: git("show", f"{base}:{path}"), count)
    after = measure(lambda path: (ROOT / path).read_text(encoding="utf-8"), count)
    print(json.dumps({"base": base, "unit": "o200k_base" if args.tokens else "characters",
                      "before": before, "after": after}, indent=2))


if __name__ == "__main__":
    main()
