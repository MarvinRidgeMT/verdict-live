"""Gate run-log lines (rule 7): every refusal is a valid run-log line with a reason code."""

import json
from pathlib import Path

from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.reasons import RULE_OF, Reason
from verdict_common.ids import is_valid_id
from verdict_common.runlog import validate_runlog_line

RUN_ID = "run-0123456789ab"
INCIDENT_ID = "inc-0123456789ab"


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_refusal_line_validates_and_carries_reason(tmp_path: Path) -> None:
    log = GateLog(tmp_path / "run.jsonl", RUN_ID, INCIDENT_ID)

    evidence_id = log.refusal(
        Reason.INCIDENT_RESOLVED, tool="patch_deployment", args={"name": "x"}, summary="frozen"
    )

    (line,) = _lines(tmp_path / "run.jsonl")
    validate_runlog_line(line)
    assert line["component"] == "gate"
    assert line["ok"] is False
    assert line["tool"] == "patch_deployment"
    assert line["extra"] == {"reason": "incident_resolved", "rule": 2}
    assert line["evidence_id"] == evidence_id
    assert is_valid_id(evidence_id)


def test_every_reason_has_a_rule_number() -> None:
    assert set(RULE_OF) == set(Reason)
    assert RULE_OF[Reason.ONE_CHANGE_PER_VERIFY_CYCLE] == 4
    assert RULE_OF[Reason.FIXED_CLAIM_WITHOUT_VERIFY] == 1
    assert RULE_OF[Reason.BUDGET_EXHAUSTED_NO_DECISION] == 6


def test_event_line_validates(tmp_path: Path) -> None:
    log = GateLog(tmp_path / "run.jsonl", RUN_ID, INCIDENT_ID)

    log.event("tier1.tool", tool="get_pods", args={}, ok=True, summary="3 pods")

    (line,) = _lines(tmp_path / "run.jsonl")
    validate_runlog_line(line)
    assert line["component"] == "tier1.tool"
    assert line["tier"] == "1"


def test_long_summary_is_truncated_to_schema_limit(tmp_path: Path) -> None:
    log = GateLog(tmp_path / "run.jsonl", RUN_ID, INCIDENT_ID)

    log.event("tier1.tool", tool="t", args={}, ok=True, summary="x" * 1000)

    (line,) = _lines(tmp_path / "run.jsonl")
    assert len(line["result_summary"]) <= 300


def test_empty_tool_and_model_names_are_normalised(tmp_path: Path) -> None:
    log = GateLog(tmp_path / "run.jsonl", RUN_ID, INCIDENT_ID)

    log.refusal(Reason.INCIDENT_RESOLVED, tool="", args={}, summary="x")
    log.event("tier1.model", tool=None, args={}, ok=True, summary="x", model="")

    first, second = _lines(tmp_path / "run.jsonl")
    validate_runlog_line(first)
    validate_runlog_line(second)
    assert first["tool"] == "<empty>"
    assert second["model"] is None
