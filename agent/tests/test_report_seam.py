"""The report seam (S4): full cited report, or an escaped minimal one; never raises."""

import json
from pathlib import Path

from agent import report

VERDICT = {
    "incident_id": "inc-3f9a1c0b7e2d",
    "run_id": "run-8c41e07b2a9d",
    "decision": "ask_human",
    "tier": "1",
    "coverage_level": 0.9,
    "cause_set": [{"cause_label": "x<b>", "score": 0.5, "evidence_ids": ["ev-0a7e4c19d58f"]}],
    "claims": [
        {"text": "see [link](http://e.vil) | <script>", "evidence_ids": ["ev-0a7e4c19d58f"]}
    ],
    "error": "boom",
}


def test_minimal_fallback_is_escaped_and_drops_a_stale_full_report(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run-8c41e07b2a9d"
    run_dir.mkdir(parents=True)  # no runlog.jsonl: the full report can't be built
    out = tmp_path / "runs" / "inc-3f9a1c0b7e2d"
    out.mkdir()
    (out / "report.json").write_text(json.dumps({"stale": True}))
    path = report.write(VERDICT, run_dir=run_dir)
    md = path.read_text()
    assert path == out / "report.md"
    assert "Not claim-checked" in md
    assert "<script>" not in md and "<b>" not in md
    assert "[link](http" not in md and "\\[link\\](http" in md  # escaped, so not a link
    assert not (out / "report.json").exists()


def test_full_report_refuses_a_folder_outside_runs(tmp_path: Path) -> None:
    run_dir = tmp_path / "elsewhere" / "run-8c41e07b2a9d"
    run_dir.mkdir(parents=True)
    try:
        report.full(run_dir)
    except ValueError as exc:
        assert "runs/" in str(exc)
    else:
        raise AssertionError("expected a refusal")
