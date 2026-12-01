"""Golden tests: recorded train incidents -> exact postmortem.md.

Each case is fixtures/golden/<case>/run/ (a copy of runs/<incident_id>/, including the
postmortem.source lines from the first generation, so reruns reuse them) and
fixtures/golden/<case>/expected.md. Regenerate after an intended change with
POSTMORTEM_REGEN=1 uv run pytest postmortem/tests/test_golden.py, then review the diff.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from postmortem.build import build_postmortem
from postmortem.citations import check
from postmortem.load import load_run, read_runlog
from postmortem.render import to_markdown

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
CASES = sorted(p.name for p in GOLDEN.iterdir() if (p / "run").is_dir()) if GOLDEN.exists() else []
GENERATED_AT = "2026-12-01T00:00:00.000Z"  # pinned so the output is byte-stable


def test_there_are_golden_cases_with_and_without_human_input():
    with_human = [c for c in CASES if (GOLDEN / c / "run" / "human_evidence.json").exists()]
    assert len(CASES) >= 2 and with_human and len(with_human) < len(CASES)


@pytest.mark.parametrize("case", CASES)
def test_golden_postmortem(case, tmp_path):
    run_dir = tmp_path / case
    shutil.copytree(GOLDEN / case / "run", run_dir)
    runlog_before = (run_dir / "runlog.jsonl").read_text()
    pm = build_postmortem(load_run(run_dir), now=GENERATED_AT)
    markdown = to_markdown(pm)
    known = {x["evidence_id"] for x in read_runlog(run_dir / "runlog.jsonl", pm.incident_id)}
    assert check(markdown, known) == []
    assert (run_dir / "runlog.jsonl").read_text() == runlog_before, "rerun added run-log lines"
    expected = GOLDEN / case / "expected.md"
    if os.environ.get("POSTMORTEM_REGEN") == "1":
        expected.write_text(markdown, encoding="utf-8")
    assert markdown == expected.read_text(encoding="utf-8")
