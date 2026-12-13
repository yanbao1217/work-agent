"""The test process freezes its executable checks and reference measurement."""

import json
import os
import runpy
import shutil
from bisect import bisect_left
from pathlib import Path


acceptance = Path(os.environ["WA_ACCEPTANCE"])
checks = acceptance / "acceptance.py"
shutil.copyfile(Path(__file__).with_name("acceptance.py"), checks)
measure = runpy.run_path(str(checks))["measure"]
position, reads = measure(bisect_left)
(acceptance / "baseline.json").write_text(json.dumps({
    "position": position,
    "reference_reads": reads,
    "max_reads": 11,
}) + "\n")
