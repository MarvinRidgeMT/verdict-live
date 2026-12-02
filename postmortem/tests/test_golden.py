"""Golden tests: run folders -> exact report.md.

Each case is fixtures/golden/<case>/run/ (a copy of the run folder, including the report's
own report.source / report.derive lines from the first generation, so reruns reuse them)
and fixtures/golden/<case>/expected.md. The cases are contract-shaped and SYNTHETIC until
S1-S3 record real train runs (see README.md there). Regenerate after an intended change with
REPORT_REGEN=1 uv run pytest postmortem/tests/test_golden.py, then review the diff.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from postmortem.load import load_run
from postmortem.pipeline import generate

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
CASES = sorted(p.name for p in GOLDEN.iterdir() if (p / "run").is_dir()) if GOLDEN.exists() else []
GENERATED_AT = "2026-12-01T00:00:00.000Z"  # pinned so the output is byte-stable
REGEN = os.environ.get("REPORT_REGEN") == "1"


def test_there_are_golden_cases_with_and_without_human_input():
    with_human = [c for c in CASES if list((GOLDEN / c / "run").rglob("human_evidence.json"))]
    assert len(CASES) >= 2 and with_human and len(with_human) < len(CASES)


def _layout(case: str, tmp_path: Path) -> tuple[Path, Path]:
    """(run folder to load, its checked-in source). A recorded live case keeps the live
    layout: run/run-<id>/ (agent files) and run/inc-<id>/ (incident files)."""
    src = GOLDEN / case / "run"
    split = sorted(p for p in src.iterdir() if p.is_dir() and p.name.startswith("run-"))
    if split:
        for folder in (p for p in src.iterdir() if p.is_dir()):
            shutil.copytree(folder, tmp_path / folder.name)
        return tmp_path / split[0].name, split[0]
    shutil.copytree(src, tmp_path / "inc-3f9a1c0b7e2d")
    return tmp_path / "inc-3f9a1c0b7e2d", src


def _lines_except_claim_check(run_dir: Path) -> list[str]:
    lines = (run_dir / "runlog.jsonl").read_text().splitlines()
    return [x for x in lines if '"tool":"claim_check"' not in x.replace(" ", "")]


@pytest.mark.parametrize("case", CASES)
def test_golden_report(case, tmp_path):
    run_dir, source = _layout(case, tmp_path)
    runlog_before = _lines_except_claim_check(run_dir)
    result = generate(load_run(run_dir), now=GENERATED_AT)
    fallback = (GOLDEN / case / "expect_fallback.txt").exists()  # the file says why
    assert result.doc["claim_check"]["passed"] is not fallback
    assert result.doc["generated_by"] == ("code_fallback" if fallback else "code")
    if REGEN:  # keep the report's own lines so the checked-in run reuses them
        shutil.copy(run_dir / "runlog.jsonl", source / "runlog.jsonl")
        (GOLDEN / case / "expected.md").write_text(result.markdown, encoding="utf-8")
    else:  # only a fallback's own claim_check lines may be added (logged on every run)
        assert _lines_except_claim_check(run_dir) == runlog_before, "rerun added lines"
    assert result.markdown == (GOLDEN / case / "expected.md").read_text(encoding="utf-8")
