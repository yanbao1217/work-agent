"""Offline review of candidate identity and the patch's whitespace."""

import json
import os
import subprocess
from pathlib import Path


candidate = os.environ["WA_CANDIDATE"]
sha = subprocess.check_output(["git", "-C", candidate, "rev-parse", "HEAD"], text=True).strip()
results = json.loads(Path(os.environ["WA_RESULTS"]).read_text())
if sha != os.environ["WA_CANDIDATE_SHA"] or sha != results["candidate"]:
    raise SystemExit("The reviewed commit differs from the measured commit.")
subprocess.run(["git", "-C", candidate, "diff", "--check", os.environ["WA_BASE_SHA"], sha], check=True)
print(f"Reviewed {sha}; git diff --check passed; runner exit {results['exit_code']}.")
