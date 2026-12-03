"""Write gate: rules 2 (freeze after success), 3/4 (one change per verify cycle), 5 (wrap-up)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from agent.stop_rules.gate import GateState, StopRuleGate, VerifyOutcome, VerifyRecord
from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.tests.factories import INCIDENT_ID, OTHER_INCIDENT_ID, iso, make_verify

WRITES = frozenset({"patch_deployment", "patch_configmap"})
READS = frozenset({"get_pods", "get_events"})


EV = "ev-00000000000a"


def _gate(log: GateLog, **kw) -> StopRuleGate:
    return StopRuleGate(INCIDENT_ID, write_tools=WRITES, read_tools=READS, log=log, **kw)


def _record(passed: bool, **kw) -> VerifyRecord:
    return VerifyRecord.from_result(
        make_verify(passed, **kw), INCIDENT_ID, evidence_id=EV, captured_at=0.0
    )


def test_first_write_is_allowed_and_starts_a_verify_cycle(gate_log, refusals) -> None:
    gate = _gate(gate_log)

    decision = gate.check("patch_deployment", {})
    gate.record_write()

    assert decision.allowed
    assert gate.state is GateState.AWAITING_VERIFY
    assert gate.writes_applied == 1
    assert refusals() == []


def test_second_write_in_one_cycle_is_refused_and_logged(gate_log, refusals) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()

    decision = gate.check("patch_configmap", {"name": "x"})

    assert not decision.allowed
    assert decision.as_tool_result() == {"refused": "one_change_per_verify_cycle"}
    assert refusals() == ["one_change_per_verify_cycle"]


def test_write_after_verify_passes_is_refused_incident_resolved(gate_log, refusals) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()
    gate.record_verify(make_verify(True), evidence_id=EV)

    decision = gate.check("patch_deployment", {})

    assert gate.state is GateState.RESOLVED
    assert decision.as_tool_result() == {"refused": "incident_resolved"}
    assert refusals() == ["incident_resolved"]


def test_reads_stay_allowed_after_resolve(gate_log, refusals) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()
    gate.record_verify(make_verify(True), evidence_id=EV)

    assert gate.check("get_pods", {}).allowed
    assert refusals() == []


def test_failed_verify_opens_a_new_cycle(gate_log, refusals) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()
    gate.record_verify(make_verify(False), evidence_id=EV)

    decision = gate.check("patch_deployment", {})

    assert gate.state is GateState.INVESTIGATING
    assert decision.allowed
    assert refusals() == []


def test_new_change_refused_during_wrap_up(gate_log, refusals) -> None:
    gate = _gate(gate_log)

    decision = gate.check("patch_deployment", {}, wrap_up=True)

    assert decision.as_tool_result() == {"refused": "wrap_up_no_new_change"}
    assert refusals() == ["wrap_up_no_new_change"]
    assert gate.check("get_pods", {}, wrap_up=True).allowed


def test_unknown_tool_counts_as_a_write(gate_log, refusals) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()

    decision = gate.check("kubectl_anything", {})

    assert not decision.allowed
    assert refusals() == ["one_change_per_verify_cycle"]


def test_record_write_without_an_allowed_check_is_a_programming_error(gate_log) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()

    try:
        gate.record_write()
    except RuntimeError:
        return
    raise AssertionError("second record_write in one cycle must raise")


def test_verify_record_passes_only_for_a_valid_passing_result_for_this_incident() -> None:
    assert _record(True).passed
    assert not _record(False).passed
    assert not _record(True, incident_id=OTHER_INCIDENT_ID).passed
    assert not _record(True, durable=False).passed


def test_verify_record_rejects_a_result_that_fails_the_schema() -> None:
    broken = make_verify(True)
    broken["checks"] = []  # schema: minItems 1

    rec = VerifyRecord.from_result(broken, INCIDENT_ID, evidence_id="ev-00000000000a")

    assert not rec.passed


def test_verify_record_pass_true_with_a_failing_check_is_not_passed() -> None:
    lying = make_verify(True)
    lying["checks"][0]["pass"] = False

    assert not VerifyRecord.from_result(lying, INCIDENT_ID, evidence_id="ev-00000000000a").passed


def test_signature_hook_can_veto_a_pass() -> None:
    rec = VerifyRecord.from_result(
        make_verify(True), INCIDENT_ID, evidence_id="ev-00000000000a", signature_ok=lambda r: False
    )

    assert not rec.passed


def test_verify_that_started_before_the_write_is_not_passed(gate_log) -> None:
    gate = _gate(gate_log)
    stale = make_verify(True, started="2026-01-01T00:00:00.000Z", ended="2026-01-01T00:05:00.000Z")
    gate.check("patch_deployment", {})
    gate.record_write()

    rec = VerifyRecord.from_result(
        stale, INCIDENT_ID, evidence_id="ev-00000000000a", not_before=gate.last_write_at
    )

    assert not rec.passed


def test_verify_that_started_after_the_write_is_passed(gate_log) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()

    rec = VerifyRecord.from_result(
        make_verify(True), INCIDENT_ID, evidence_id="ev-00000000000a", not_before=gate.last_write_at
    )

    assert rec.passed


def test_unparseable_started_fails_closed_instead_of_raising(gate_log) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()
    lower = make_verify(True)
    lower["started"] = lower["started"].replace("T", "t").replace("Z", "z")

    rec = VerifyRecord.from_result(
        lower, INCIDENT_ID, evidence_id="ev-00000000000a", not_before=gate.last_write_at
    )

    assert rec.passed  # lowercase t/z is valid RFC 3339; parsed, not crashed


# --- Codex round 1: an untrustworthy verify must not open a new cycle -----------------


def _write_then_verify(gate: StopRuleGate, result: object | Callable[[], object]) -> VerifyRecord:
    """Record a write, then a raw verify result. Pass a factory to build verify.json after the
    write, so its `started` is never earlier than the write (anything else is used as given)."""
    gate.check("patch_deployment", {})
    gate.record_write()
    if callable(result):
        result = result()
    return gate.record_verify(result, evidence_id=EV)


def test_wrong_incident_verify_is_invalid_and_keeps_writes_blocked(gate_log, refusals) -> None:
    gate = _gate(gate_log)

    rec = _write_then_verify(gate, lambda: make_verify(False, incident_id=OTHER_INCIDENT_ID))

    assert rec.outcome is VerifyOutcome.INVALID
    assert gate.state is GateState.AWAITING_VERIFY
    assert not gate.check("patch_deployment", {}).allowed
    assert refusals() == ["one_change_per_verify_cycle"]


def test_malformed_stale_or_unsigned_verify_is_invalid(gate_log) -> None:
    broken = make_verify(False)
    broken["checks"] = []
    stale = make_verify(False, started="2026-01-01T00:00:00.000Z")
    cases = [
        (broken, {}),
        (stale, {}),
        (make_verify(False), {"signature_ok": lambda r: False}),
        (make_verify(True), {"signature_ok": lambda r: 1 / 0}),  # a raising hook
        ("not a mapping", {}),
    ]
    for result, kw in cases:
        gate = _gate(gate_log, **kw)
        rec = _write_then_verify(gate, result)
        assert rec.outcome is VerifyOutcome.INVALID, result
        assert gate.state is GateState.AWAITING_VERIFY


def test_valid_failing_verify_is_fail(gate_log) -> None:
    gate = _gate(gate_log)

    rec = _write_then_verify(gate, lambda: make_verify(False))

    assert rec.outcome is VerifyOutcome.FAIL
    assert gate.state is GateState.INVESTIGATING


def test_verify_starting_even_slightly_before_the_write_is_invalid(gate_log) -> None:
    write_at = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    gate = _gate(gate_log, wall_now=lambda: write_at)
    early = make_verify(True, started=iso(write_at - timedelta(milliseconds=500)))

    rec = _write_then_verify(gate, early)

    assert rec.outcome is VerifyOutcome.INVALID


# --- Codex round 2: the gate classifies raw results itself; resolved is terminal -------


def test_verify_without_a_pending_write_is_ignored(gate_log) -> None:
    gate = _gate(gate_log)

    gate.record_verify(make_verify(True), evidence_id=EV)

    assert gate.state is GateState.INVESTIGATING
    assert gate.last_verify is None


def test_resolved_is_terminal(gate_log) -> None:
    gate = _gate(gate_log)
    _write_then_verify(gate, lambda: make_verify(True))

    gate.record_verify(make_verify(False), evidence_id="ev-00000000000b")

    assert gate.state is GateState.RESOLVED
    assert gate.last_verify.evidence_id == EV
    assert not gate.check("patch_deployment", {}).allowed


def test_record_verify_does_not_accept_a_prebuilt_record(gate_log) -> None:
    gate = _gate(gate_log)
    gate.check("patch_deployment", {})
    gate.record_write()
    forged = VerifyRecord(
        result={"pass": True}, evidence_id=EV, captured_at=0.0, outcome=VerifyOutcome.PASS
    )

    rec = gate.record_verify(forged, evidence_id=EV)  # treated as a raw (invalid) result

    assert rec.outcome is VerifyOutcome.INVALID
    assert gate.state is GateState.AWAITING_VERIFY
