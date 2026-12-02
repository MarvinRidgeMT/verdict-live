"""Guard: no included makefile may override the knobs `make e2e` documents."""

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_e2e_knobs_are_not_overridden():
    out = subprocess.run(
        ["make", "-n", "e2e"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    line = next(x for x in out.splitlines() if "integration.e2e" in x)
    assert re.search(r"--evidence (real|mock|auto)\b", line), line
    assert re.search(r"--agent (real|mock|auto)\b", line), line
