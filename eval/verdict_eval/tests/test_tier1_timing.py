"""tier1_timing: time-to-answer and wrap-up rate from Tier 1 run folders (offline)."""

import json

from verdict_eval.tier1_timing import main, run_timing, summarize


def _line(ts, component, **kw):
    return json.dumps({"ts": ts, "component": component, **kw})


def _run(tmp, name, lines, verdict=None):
    d = tmp / name
    d.mkdir()
    (d / "runlog.jsonl").write_text("\n".join(lines) + "\n")
    if verdict is not None:
        (d / "verdict.json").write_text(json.dumps(verdict))
    return d


def test_run_timing_spans_first_tier1_line_to_verdict(tmp_path):
    d = _run(tmp_path, "tier1-gate-run-1", [
        _line("2026-12-03T00:00:00Z", "evidence"),
        _line("2026-12-03T00:00:10Z", "tier1.facts"),
        _line("2026-12-03T00:00:14Z", "tier1.investigate", model="m", latency_ms=4000,
              cost_usd=0.05),
        _line("2026-12-03T00:00:40Z", "verdict"),
    ], {"decision": "ask_human"})  # fmt: skip
    r = run_timing(d)
    assert r["tier1_s"] == 30.0 and r["list_usd"] == 0.05
    assert r["wrap_up"] is False and r["decision"] == "ask_human"


def test_wrap_up_detected_from_the_hand_off_reason(tmp_path):
    d = _run(tmp_path, "tier1-gate-run-2", [
        _line("2026-12-03T00:00:00Z", "tier1.facts"),
        _line("2026-12-03T00:03:20Z", "verdict"),
    ], {"decision": "ask_human", "reason": "wrap up (time 200s of 240s): handed over"})  # fmt: skip
    assert run_timing(d)["wrap_up"] is True


def test_summary_and_cli(tmp_path, capsys):
    rows = [
        {"tier1_s": 10.0, "list_usd": 0.03, "wrap_up": False},
        {"tier1_s": 200.0, "list_usd": 0.5, "wrap_up": True},
    ]
    s = summarize(rows, 240, 1.5)
    assert s["wrap_up_fired"] == 1 and s["wrap_up_rate"] == 0.5 and s["wrap_up_at_s"] == 192
    assert s["tier1_s"]["max"] == 200.0
    _run(tmp_path, "tier1-gate-run-3", [
        _line("2026-12-03T00:00:00Z", "tier1.facts"), _line("2026-12-03T00:00:05Z", "verdict"),
    ])  # fmt: skip
    assert main(["--runs", str(tmp_path), "--out", str(tmp_path / "t.json")]) == 0
    assert json.loads((tmp_path / "t.json").read_text())["summary"]["runs"] == 1
    assert main(["--runs", str(tmp_path / "nothing")]) == 2
