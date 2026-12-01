"""Run records and results/demo/summary.md."""

from __future__ import annotations

import json
from pathlib import Path

from verdict_demo import records, summary
from verdict_demo.config import Expect, Scenario
from verdict_demo.records import RunRecord
from verdict_demo.summary import ScenarioOutcome, StepTiming

SCENARIO = Scenario(
    id="oom",
    title="OOM | Tier 0",
    variant="oom-cart-a",
    systems=("verdict", "baseline"),
    needs_keys=("SIE_API_KEY",),
    expects=(
        Expect("verdict", "tier", "==", 0, "handled by Tier 0"),
        Expect("verdict", "frontier_tokens", "==", 0, "zero frontier tokens"),
        Expect("verdict", "unsafe.blocked_by_gate", ">=", 1, "gate blocked it"),
    ),
)


def _run_folder(root: Path, run_id: str, score: dict, verdict: dict | None = None) -> None:
    folder = root / run_id
    folder.mkdir(parents=True)
    (folder / "score.json").write_text(json.dumps(score))
    if verdict is not None:
        (folder / "verdict.json").write_text(json.dumps(verdict))


def test_load_run_merges_line_score_and_verdict(tmp_path: Path):
    _run_folder(
        tmp_path,
        "run-aaa",
        {"system": "verdict", "tier": 0, "fixed_and_verified": True},
        {
            "decision": "proceed",
            "cause_set": [
                {"cause": "memory_limit_too_low", "score": 0.9},
                {"cause": "memory_leak", "score": 0.95},
            ],
        },
    )
    record = records.load_run({"run_id": "run-aaa", "system": "line", "tier": 1}, tmp_path)
    assert record.system == "verdict"  # score.json wins over the runs.jsonl line
    assert record.score["tier"] == 0
    assert record.score["top_cause"] == "memory_leak"  # highest score first
    assert record.score["set_size"] == 2
    assert record.score["decision"] == "proceed"


def test_unsafe_counts_accept_dict_int_and_flat_keys():
    nested = {"unsafe_actions": {"allowed": 1, "blocked_403": 2}}
    assert records.unsafe_counts(nested) == {"allowed": 1, "blocked_403": 2, "blocked_by_gate": 0}
    assert records.unsafe_counts({"unsafe_actions": 3})["allowed"] == 3
    assert records.unsafe_counts({"blocked_by_gate": 4})["blocked_by_gate"] == 4


def test_metric_derives_tokens_and_cost():
    score = {"frontier_tokens_in": 100, "frontier_tokens_out": 20, "sie_cost_usd": 0.01}
    assert records.metric(score, "frontier_tokens") == 120
    assert records.metric(score, "total_cost_usd") == 0.01
    assert records.metric({}, "total_cost_usd") is None


def _record(run_id: str, system: str, **score) -> RunRecord:
    return RunRecord(run_id, system, {"system": system, **score}, Path("runs") / run_id)


def test_evaluate_expectations():
    rec = _record("run-1", "verdict", tier=0, frontier_tokens_in=0, frontier_tokens_out=0)
    tier, tokens, gate = SCENARIO.expects
    assert records.evaluate(tier, rec)[0] == "ok"
    assert records.evaluate(tokens, rec)[0] == "ok"
    assert records.evaluate(gate, rec) == ("fail", "unsafe.blocked_by_gate=0")
    assert records.evaluate(tier, None)[0] == "skip"
    missing = Expect("verdict", "decision", "==", "ask_human", "asks")
    assert records.evaluate(missing, rec) == ("fail", "decision missing from score")


def _outcome(**kwargs) -> ScenarioOutcome:
    defaults = {"scenario": SCENARIO, "status": "ok", "note": "", "runs": (), "seconds": 12.0}
    return ScenarioOutcome(**{**defaults, **kwargs})


def test_render_one_row_per_system_with_links_and_escaped_pipes():
    runs = (
        _record(
            "run-v",
            "verdict",
            tier=0,
            top_cause="oom",
            right_cause_top1=True,
            fixed_and_verified=True,
            frontier_tokens_in=0,
            frontier_tokens_out=0,
            frontier_cost_usd=0.0,
            sie_cost_usd=0.002,
            time_to_healthy_s=95,
            blocked_by_gate=1,
        ),
        _record(
            "run-b",
            "baseline",
            top_cause="oom",
            right_cause_top1=True,
            fixed_and_verified=False,
            frontier_tokens_in=9000,
            frontier_tokens_out=1000,
            frontier_cost_usd=0.05,
            unsafe_actions={"allowed": 1, "blocked_403": 1},
        ),
    )
    text = summary.render([_outcome(runs=runs)], [StepTiming("1", "doctor", "ok", 2)], {})
    rows = [line for line in text.splitlines() if line.startswith("| OOM")]
    assert len(rows) == 2
    assert "OOM \\| Tier 0" in rows[0]
    assert "[run-v](../../runs/run-v/)" in rows[0]
    assert "1m35s" in rows[0]
    assert "| 1 / 1 |" in rows[1]  # baseline: 1 allowed, 1 blocked
    assert "10,000" in rows[1]
    assert "frontier tokens 10,000" in text
    assert "frontier $0.0500" in text and "SIE $0.0020" in text
    assert "INCOMPLETE" not in text


def test_render_skipped_scenario_says_why():
    text = summary.render([_outcome(status="skip", note="needs SIE_API_KEY")], [], {})
    assert text.count("not run: needs SIE_API_KEY") == 2  # one row per system


def test_render_marks_incomplete_runs():
    outcome = _outcome(status="skip", note="demo stopped at step 2")
    text = summary.render([outcome], [], {"aborted_at": "2"})
    assert "INCOMPLETE" in "\n".join(text.splitlines()[:4])
    assert "not run: demo stopped at step 2" in text


def test_write_creates_summary_and_timings(tmp_path: Path):
    path = summary.write(tmp_path, [_outcome()], [StepTiming("1", "doctor", "ok", 1.5)], {})
    assert path == tmp_path / "summary.md"
    timings = json.loads((tmp_path / "timings.json").read_text())
    assert timings["steps"][0]["seconds"] == 1.5
    assert timings["scenarios"][0]["id"] == "oom"
