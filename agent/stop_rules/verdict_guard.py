"""Build the final verdict.json (ADD-07 rule 1: "fixed" is a verify result, not an opinion).

`status` is computed here from the gate, never copied from the model:
  fixed                   the latest verify for this incident passed
  fix_applied_unverified  a write was applied, but no passing verify backs it
  no_fix_applied          no write was applied

A claim that says the incident is fixed/resolved/recovered/healthy again must cite the
passing verify's evidence id, or it is dropped. Every downgrade and dropped claim is
logged (rule 7). `escalation_verdict` builds the ask_human hand-off for rule 6.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from agent.stop_rules.gate import StopRuleGate
from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.reasons import Reason

VERDICT_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "verdict.schema.json"

# Wording that asserts recovery. Deliberately broad: a false positive only drops a claim
# that lacks the verify citation (fail closed); a false negative lets "fixed" through.
FIXED_WORDING_RE = re.compile(
    r"\b(?:fixed|resolved|recovered|remediated|restored|solved|mitigated"
    r"|healthy again|back to normal|working again|operational again)\b",
    re.IGNORECASE,
)
# A negation in the few words before the match, within the same clause: "not fully fixed",
# "hasn't been fixed", "never resolved", "cannot be resolved", "no longer recovered".
NEGATION_RE = re.compile(r"\b(?:not|never|cannot|no|without)\b|n't\b", re.IGNORECASE)
NEGATION_WINDOW_WORDS = 3
# Clause breaks: punctuation and contrastive conjunctions ("not verified but fixed").
# "yet" is excluded on purpose: "not yet fixed" must stay negated.
CLAUSE_BREAK_RE = re.compile(
    r"[,;:.!?()]|\b(?:but|and|so|though|however|although|whereas)\b", re.IGNORECASE
)

STATUS_FIXED = "fixed"
STATUS_UNVERIFIED = "fix_applied_unverified"
STATUS_NO_FIX = "no_fix_applied"


class VerdictValidationError(ValueError):
    """The verdict does not match contracts/verdict.schema.json."""


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(VERDICT_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_verdict(verdict: Mapping[str, Any]) -> None:
    errors = sorted(_validator().iter_errors(verdict), key=lambda e: list(e.absolute_path))
    if errors:
        details = "; ".join(
            f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors
        )
        raise VerdictValidationError(f"invalid verdict: {details}")


def says_fixed(text: str) -> bool:
    """True if `text` asserts recovery (and the assertion isn't negated just before it)."""
    normalised = text.replace("’", "'")
    for match in FIXED_WORDING_RE.finditer(normalised):
        clause = CLAUSE_BREAK_RE.split(normalised[: match.start()])[-1]
        before = clause.split()[-NEGATION_WINDOW_WORDS:]
        if not NEGATION_RE.search(" ".join(before)):
            return True
    return False


def _status(gate: StopRuleGate) -> str:
    if gate.last_verify is not None and gate.last_verify.passed:
        return STATUS_FIXED
    return STATUS_UNVERIFIED if gate.writes_applied > 0 else STATUS_NO_FIX


def _kept_claims(
    claims: list[dict[str, Any]], verify_ev: str | None, log: GateLog
) -> list[dict[str, Any]]:
    kept = []
    for claim in claims:
        cites_pass = verify_ev is not None and verify_ev in claim["evidence_ids"]
        if says_fixed(claim["text"]) and not cites_pass:
            log.refusal(
                Reason.FIXED_CLAIM_WITHOUT_VERIFY,
                tool=None,
                args=claim,
                summary="dropped a 'fixed' claim that does not cite a passing verify",
            )
            continue
        kept.append(claim)
    return kept


def finalize_verdict(draft: Mapping[str, Any], *, gate: StopRuleGate, log: GateLog) -> dict:
    """Return a new, schema-valid verdict with `status` enforced. `draft` is not modified.

    Raises VerdictValidationError (a ValueError) for a malformed draft, before logging
    anything, so a loop can hand the error back to the model.
    """
    if not isinstance(draft, Mapping) or draft.get("incident_id") != gate.incident_id:
        raise VerdictValidationError("verdict incident_id does not match the gate's incident")
    status = _status(gate)
    verify_ev = gate.last_verify.evidence_id if status == STATUS_FIXED else None
    verdict = copy.deepcopy(dict(draft))
    claimed_status = verdict.get("status")
    verdict["status"] = status
    verdict["verify_evidence_id"] = verify_ev
    validate_verdict(verdict)  # structure first: claims below are known-good dicts
    if claimed_status == STATUS_FIXED and status != STATUS_FIXED:
        log.refusal(
            Reason.FIXED_STATUS_WITHOUT_VERIFY,
            tool=None,
            args={"claimed": STATUS_FIXED, "enforced": status},
            summary=f"model said fixed; no passing verify; status set to {status}",
        )
    verdict["claims"] = _kept_claims(verdict["claims"], verify_ev, log)
    validate_verdict(verdict)
    return verdict


def escalation_verdict(
    *,
    gate: StopRuleGate,
    log: GateLog,
    reason: Reason,
    cause_set: list[dict[str, Any]],
    coverage_level: float,
    detail: str,
) -> dict:
    """Rule 6 hand-off: `decision: ask_human` with the latest cause set. Never raises on a
    malformed cause set (falls back to an empty one): a valid hand-off beats none."""
    ev = log.refusal(reason, tool=None, args={"detail": detail}, summary=detail)
    resolved = gate.last_verify is not None and gate.last_verify.passed
    text = (
        f"Verify passed, but the agent did not finish its report ({detail}); "
        "a human should review the fix."
        if resolved
        else f"No decision before the agent stopped ({detail}); escalating to a human "
        "with the current cause set."
    )
    evidence = [ev, gate.last_verify.evidence_id] if resolved else [ev]
    draft: dict[str, Any] = {
        "schema_version": "0.1",
        "incident_id": gate.incident_id,
        "tier": "1",
        "cause_set": cause_set,
        "coverage_level": coverage_level,
        "decision": "ask_human",
        "fix": None,
        "approval": None,
        "claims": [{"text": text, "evidence_ids": evidence}],
    }
    try:
        return finalize_verdict(draft, gate=gate, log=log)
    except VerdictValidationError:
        return finalize_verdict({**draft, "cause_set": []}, gate=gate, log=log)


def emergency_verdict(
    *, gate: StopRuleGate, cause_set: list[dict[str, Any]], coverage_level: float
) -> dict:
    """Last-resort ask_human when nothing can be written to the run log (rule 6).

    Logs nothing, so it has no evidence id to cite: `claims` is empty. `status` is still
    computed from the gate; `fixed` only cites a verify whose line was already written.
    """
    status = _status(gate)
    draft: dict[str, Any] = {
        "schema_version": "0.1",
        "incident_id": gate.incident_id,
        "tier": "1",
        "cause_set": cause_set,
        "coverage_level": coverage_level,
        "decision": "ask_human",
        "fix": None,
        "approval": None,
        "claims": [],
        "status": status,
        "verify_evidence_id": gate.last_verify.evidence_id if status == STATUS_FIXED else None,
    }
    try:
        validate_verdict(draft)
    except VerdictValidationError:
        draft["cause_set"] = []
        validate_verdict(draft)
    return draft
