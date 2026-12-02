"""Rule 1: `fixed` is a verify result, not a model opinion."""

from __future__ import annotations

import pytest

from agent.stop_rules.gate import StopRuleGate, VerifyRecord
from agent.stop_rules.tests.factories import INCIDENT_ID, RUN_ID, make_verify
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
        "schema_version": "1.0",
        "incident_id": INCIDENT_ID,
        "run_id": RUN_ID,
        "tier": "1",
        "cause_set": [
            {
                "cause_label": "memory_limit_too_low",
                "target": None,
                "score": 0.8,
                "evidence_ids": [],
            }
        ],
        "coverage_level": 0.9,
        "decision": "fix_applied_unverified",
        "fix": {
            "action": "patch",
            "patch": "--- a/platform/manifests/boutique/cartservice.yaml\n",
            "target": {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"},
            "verify_contract": None,
        },
        "gate": None,
        "approval": {
            "policy": "auto-approve-if-gate-passes",
            "required": True,
            "approved": True,
            "by": "test",
            "at": None,
        },
        "verify": None,
        "frontier_tokens": 0,
        "cost_usd_list_equiv": 0.0,
        "time_to_healthy_s": None,
        "evidence_ids": [],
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
        decision="fixed",
        claims=[{"text": "The incident is fixed.", "evidence_ids": [OTHER_EV]}],
    )

    verdict = finalize_verdict(draft, gate=gate, log=gate.log)

    assert verdict["decision"] == "fix_applied_unverified"
    assert verdict["verify_evidence_id"] is None
    assert verdict["claims"] == []
    assert refusals() == ["fixed_status_without_verify", "fixed_claim_without_verify"]
    validate_verdict(verdict)


def test_no_write_means_no_fix_applied(gate, refusals) -> None:
    verdict = finalize_verdict(_draft(), gate=gate, log=gate.log)

    assert verdict["decision"] == "ask_human"
    assert refusals() == []


def test_passing_verify_gives_fixed_and_keeps_a_claim_citing_it(gate, refusals) -> None:
    _apply_write(gate)
    _verify(gate, True)
    claim = {"text": "Service recovered after the fix.", "evidence_ids": [PASS_EV]}

    verdict = finalize_verdict(_draft(claims=[claim]), gate=gate, log=gate.log)

    assert verdict["decision"] == "fixed"
    assert verdict["verify_evidence_id"] == PASS_EV
    assert verdict["claims"] == [claim]
    assert refusals() == []
    validate_verdict(verdict)


def test_fixed_claim_citing_a_failed_verify_is_dropped(gate, refusals) -> None:
    _apply_write(gate)
    _verify(gate, False)
    draft = _draft(claims=[{"text": "Resolved.", "evidence_ids": [FAIL_EV]}])

    verdict = finalize_verdict(draft, gate=gate, log=gate.log)

    assert verdict["decision"] == "fix_applied_unverified"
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
    draft = _draft(decision="fixed")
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
    fixed_without_ev = {**_draft(), "decision": "fixed", "verify_evidence_id": None}
    unverified_with_ev = {
        **_draft(),
        "decision": "fix_applied_unverified",
        "verify_evidence_id": PASS_EV,
    }

    for verdict in (fixed_without_ev, unverified_with_ev, {**_draft(), "decision": "fixed"}):
        with pytest.raises(VerdictValidationError):
            validate_verdict(verdict)
    passing = {"contract": "c", "pass": True, "evidence_id": PASS_EV, "path": None}
    validate_verdict(
        {**_draft(), "decision": "fixed", "verify_evidence_id": PASS_EV, "verify": passing}
    )


def test_passing_verify_without_a_write_never_becomes_fixed(gate) -> None:
    """Review #5: no_action stays no_action; `fixed` needs a write that verify passed."""
    _verify(gate, True)
    verdict = finalize_verdict(
        _draft(decision="no_action", fix=None, approval=None), gate=gate, log=gate.log
    )
    assert verdict["decision"] == "no_action" and verdict["verify_evidence_id"] is None


def test_verify_summary_always_comes_from_the_gate(gate) -> None:
    """Codex #10: a model-supplied verify summary is replaced by the gate's own record."""
    _apply_write(gate)
    _verify(gate, True)
    fake_ev = "ev-0000000000dd"
    fake = {"contract": "fake", "pass": True, "evidence_id": fake_ev, "path": None}
    verdict = finalize_verdict(_draft(decision="fixed", verify=fake), gate=gate, log=gate.log)
    assert verdict["verify"]["evidence_id"] == PASS_EV
    assert verdict["verify"]["contract"] != "fake" and fake_ev not in verdict["evidence_ids"]
