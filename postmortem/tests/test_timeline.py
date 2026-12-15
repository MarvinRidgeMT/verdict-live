from postmortem.load import load_run
from postmortem.timeline import build_timeline


def _rows(run_dir):
    return build_timeline(load_run(run_dir))


def test_rows_are_sorted_utc_and_all_cited(run_dir):
    rows = _rows(run_dir)
    stamps = [r.ts for r in rows]
    assert stamps == sorted(stamps)
    assert all(r.ts.utcoffset().total_seconds() == 0 for r in rows)
    assert all(r.evidence_id.startswith("ev-") for r in rows)


def test_timeline_has_alerts_agent_gate_approval_and_verify(run_dir):
    sources = {r.source for r in _rows(run_dir)}
    assert {"alert", "agent", "gate", "approval", "verify"} <= sources


def test_alert_rows_come_from_incident(run_dir):
    alerts = [r for r in _rows(run_dir) if r.source == "alert"]
    names = [r.text.split(" ")[0] for r in alerts]
    assert names == ["KubePodCrashLooping", "FrontendHighErrorRate"]


def test_gate_refusal_row(run_dir):
    gate = [r for r in _rows(run_dir) if r.source == "gate"]
    assert any(r.text.startswith("Refused") for r in gate)
    assert any(r.evidence_id == "ev-e93b05d7a16f" for r in gate)


def test_foreign_incident_lines_are_not_in_timeline(run_dir):
    assert all(r.evidence_id != "ev-111111111111" for r in _rows(run_dir))


def test_postmortem_source_lines_are_not_agent_actions(run_dir):
    _rows(run_dir)  # writes postmortem.source lines
    rows = _rows(run_dir)
    assert not any("read." in r.text for r in rows if r.source == "agent")


def test_no_human_rows_without_human_input(run_dir):
    assert not [r for r in _rows(run_dir) if r.source.startswith("human")]


def test_human_rows_merge_in_time_order_with_check_results(human_run_dir):
    rows = _rows(human_run_dir)
    human = [r for r in rows if r.source.startswith("human")]
    assert [r.check for r in human] == ["confirmed", "contradicted", "unverifiable"]
    # the +05:30 message lands at 14:04:40Z: after the 14:03 alert, before the voice note
    early = [r for r in rows if r.ts.hour == 14 and r.ts.minute < 7]
    order = [(r.source, r.ts.strftime("%H:%M:%S")) for r in early]
    assert order[:5] == [
        ("alert", "14:01:30"),
        ("human (chat)", "14:02:10"),
        ("alert", "14:03:00"),
        ("human (chat)", "14:04:40"),
        ("human (voice)", "14:06:05"),
    ]


def test_human_timeline_alert_rows_are_not_duplicated(human_run_dir):
    alerts = [r for r in _rows(human_run_dir) if r.source == "alert"]
    assert len(alerts) == 2


def _append_runlog(run_dir, component, evidence_id, tool="t"):
    import json

    first = json.loads((run_dir / "runlog.jsonl").read_text(encoding="utf-8").splitlines()[0])
    line = dict(first, component=component, tool=tool, evidence_id=evidence_id, ok=True)
    line["result_summary"] = f"{component} line"
    with (run_dir / "runlog.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def test_evidence_fallback_and_human_lines_are_not_agent_rows(run_dir):
    skipped = {
        "evidence": "ev-a00000000001",
        "fallback.extract": "ev-a00000000002",
        "human.read": "ev-a00000000003",
        "human.message": "ev-a00000000004",
        "human.claim": "ev-a00000000005",
    }
    for component, ev in skipped.items():
        _append_runlog(run_dir, component, ev)
    _append_runlog(run_dir, "tier1.decide", "ev-a00000000006", tool="decide")
    rows = _rows(run_dir)
    ids = {r.evidence_id for r in rows}
    assert not ids & set(skipped.values())
    kept = [r for r in rows if r.evidence_id == "ev-a00000000006"]
    assert [(r.source, r.text) for r in kept] == [
        ("agent", "tier1.decide decide: tier1.decide line")
    ]
    assert any(r.source == "agent" and "mcp_read" in r.text for r in rows)  # existing rows stay
