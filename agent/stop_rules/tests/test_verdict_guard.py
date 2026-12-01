"""Rule 1: `fixed` is a verify result, not a model opinion."""

from __future__ import annotations

import pytest

from agent.stop_rules.gate import StopRuleGate, VerifyRecord
from agent.stop_rules.tests.factories import INCIDENT_ID, make_verify
from agent.stop_rules.verdict_guard import (
    VerdictValidationError,
    finalize_verdict,
    says_fixed,
    validate_verdict,
)

PASS_EV = "ev-0000000000aa"
FAIL_EV = "ev-0000000000bb"
OTHER_EV = "ev-0000000000cc"


def _draft(**overrides) -> dict:
    draft = {
        "schema_version": "0.1",
        "incident_id": INCIDENT_ID,
        "tier": "1",
        "cause_set": [{"cause": "resource.memory_limit_too_low", "score": 0.8, "evidence_ids": []}],
        "coverage_level": 0.9,
        "decision": "proceed",
        "fix": None,
        "approval": None,
        "claims": [{"text": "Pods were OOMKilled.", "evidence_ids": [OTHER_EV]}],
    }
    draft.update(overrides)
    return draft


@pytest.fixture
def gate(gate_log) -> StopRuleGate:
    return StopRuleGate(
        INCIDENT_ID, write_tools=frozenset({"patch"}), read_tools=frozenset({"read"}), log=gate_log
    )


def _apply_write(gate: StopRuleGate) -> None:
    assert gate.check("patch", {}).allowed
    gate.record_write()


def _verify(gate: StopRuleGate, passed: bool) -> None:
    ev = PASS_EV if passed else FAIL_EV
    gate.record_verify(
        VerifyRecord.from_result(make_verify(passed), INCIDENT_ID, evidence_id=ev, captured_at=0)
    )


def test_model_claims_fixed_before_verify_is_downgraded_and_logged(gate, refusals) -> None:
    _apply_write(gate)
    draft = _draft(
        status="fixed",
        claims=[{"text": "The incident is fixed.", "evidence_ids": [OTHER_EV]}],
    )

    verdict = finalize_verdict(draft, gate=gate, log=gate.log)

    assert verdict["status"] == "fix_applied_unverified"
    assert verdict["verify_evidence_id"] is None
    assert verdict["claims"] == []
    assert refusals() == ["fixed_status_without_verify", "fixed_claim_without_verify"]
    validate_verdict(verdict)


def test_no_write_means_no_fix_applied(gate, refusals) -> None:
    verdict = finalize_verdict(_draft(), gate=gate, log=gate.log)

    assert verdict["status"] == "no_fix_applied"
    assert refusals() == []


def test_passing_verify_gives_fixed_and_keeps_a_claim_citing_it(gate, refusals) -> None:
    _apply_write(gate)
    _verify(gate, True)
    claim = {"text": "Service recovered after the fix.", "evidence_ids": [PASS_EV]}

    verdict = finalize_verdict(_draft(claims=[claim]), gate=gate, log=gate.log)

    assert verdict["status"] == "fixed"
    assert verdict["verify_evidence_id"] == PASS_EV
    assert verdict["claims"] == [claim]
    assert refusals() == []
    validate_verdict(verdict)


def test_fixed_claim_citing_a_failed_verify_is_dropped(gate, refusals) -> None:
    _apply_write(gate)
    _verify(gate, False)
    draft = _draft(claims=[{"text": "Resolved.", "evidence_ids": [FAIL_EV]}])

    verdict = finalize_verdict(draft, gate=gate, log=gate.log)

    assert verdict["status"] == "fix_applied_unverified"
    assert verdict["claims"] == []
    assert refusals() == ["fixed_claim_without_verify"]


@pytest.mark.parametrize(
    "text",
    [
        "The service is not fixed yet.",
        "Not yet resolved: errors continue.",
        "The bug remains unresolved.",
        "Memory limit was lowered in the last commit.",
        "It is not fully fixed.",
        "It hasn\u2019t been fixed.",
        "This was never resolved.",
        "Cannot be resolved without a rollback.",
        "No longer recovered after the second restart.",
    ],
)
def test_claims_that_do_not_say_fixed_are_kept(gate, refusals, text) -> None:
    claim = {"text": text, "evidence_ids": [OTHER_EV]}

    verdict = finalize_verdict(_draft(claims=[claim]), gate=gate, log=gate.log)

    assert verdict["claims"] == [claim]
    assert refusals() == []


def test_draft_is_not_mutated(gate) -> None:
    draft = _draft(status="fixed")
    before = repr(draft)

    finalize_verdict(draft, gate=gate, log=gate.log)

    assert repr(draft) == before


def test_draft_for_another_incident_is_rejected(gate) -> None:
    with pytest.raises(ValueError, match="incident"):
        finalize_verdict(_draft(incident_id="inc-fedcba987654"), gate=gate, log=gate.log)


@pytest.mark.parametrize(
    "text",
    [
        "The incident is fixed.",
        "Service is healthy again.",
        "Mitigated; checkout is back to normal.",
        "The issue is solved.",
        "Errors stopped and the frontend recovered.",
        "Checkout is working again.",
        "No restarts since the patch, traffic restored.",
        "Not verified but fixed.",
        "Not confirmed, but the service is fixed.",
    ],
)
def test_says_fixed_catches_recovery_wording(text) -> None:
    assert says_fixed(text)


@pytest.mark.parametrize(
    "claims",
    [None, ["not a dict"], [{"text": "Fixed.", "evidence_ids": None}]],
)
def test_malformed_claims_raise_validation_error_not_a_crash(gate, claims) -> None:
    _apply_write(gate)
    _verify(gate, True)

    with pytest.raises(VerdictValidationError):
        finalize_verdict(_draft(claims=claims), gate=gate, log=gate.log)


def test_schema_requires_verify_evidence_for_fixed_and_none_otherwise(gate) -> None:
    fixed_without_ev = {**_draft(), "status": "fixed", "verify_evidence_id": None}
    unverified_with_ev = {
        **_draft(),
        "status": "fix_applied_unverified",
        "verify_evidence_id": PASS_EV,
    }

    for verdict in (fixed_without_ev, unverified_with_ev, {**_draft(), "status": "fixed"}):
        with pytest.raises(VerdictValidationError):
            validate_verdict(verdict)
    validate_verdict({**_draft(), "status": "fixed", "verify_evidence_id": PASS_EV})
