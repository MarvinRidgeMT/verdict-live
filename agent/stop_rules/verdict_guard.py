"""Build the final verdict.json (ADD-07 rule 1: "fixed" is a verify result, not an opinion).

Verdict v1.0 folds the old `status` into `decision`. The decision is enforced here from the
gate, never copied from the model:
  fixed                   only if the latest verify for this incident passed
  fix_applied_unverified  a write was applied, but no passing verify backs it
  (anything else)         kept as drafted, except that `fixed` or `fix_applied_unverified`
                          without any write becomes ask_human
`verify_evidence_id` and `time_to_healthy_s` are set only for `fixed`.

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
ASK_HUMAN = "ask_human"
HUMAN_DECISIONS = frozenset({ASK_HUMAN, "blocked"})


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


def _enforced_decision(claimed: str, gate: StopRuleGate, has_fix: bool) -> str:
    passed = gate.last_verify is not None and gate.last_verify.passed
    if passed and gate.writes_applied > 0:  # fixed = a write that verify passed
        return claimed if claimed in HUMAN_DECISIONS else STATUS_FIXED
    if gate.writes_applied > 0 and has_fix:  # a change landed: the verdict must say so
        return claimed if claimed == "blocked" else STATUS_UNVERIFIED
    if gate.writes_applied > 0:  # no fix to cite (a hand-off): ask a human, the claim says why
        return ASK_HUMAN
    return ASK_HUMAN if claimed in (STATUS_FIXED, STATUS_UNVERIFIED) else claimed


def _verify_summary(gate: StopRuleGate) -> dict[str, Any]:
    """The verify behind the decision, from the gate's recorded result (never the model)."""
    record = gate.last_verify
    result = record.result if isinstance(record.result, Mapping) else {}
    return {
        "contract": str(result.get("contract", "")),
        "pass": record.passed,
        "evidence_id": record.evidence_id,
        "path": None,
    }


def _cited_ids(verdict: Mapping[str, Any]) -> list[str]:
    """Every id the verdict cites. Malformed parts are skipped; validation reports them."""
    ids: list[Any] = []
    for key in ("evidence_ids",):
        ids += verdict.get(key) if isinstance(verdict.get(key), list) else []
    for section in ("cause_set", "claims"):
        items = verdict.get(section)
        for item in items if isinstance(items, list) else []:
            cited = item.get("evidence_ids") if isinstance(item, Mapping) else None
            ids += cited if isinstance(cited, list) else []
    ids.append(verdict.get("verify_evidence_id"))
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and i))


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
    """Return a new, schema-valid verdict with the decision enforced. `draft` is unchanged.

    Raises VerdictValidationError (a ValueError) for a malformed draft, before logging
    anything, so a loop can hand the error back to the model.
    """
    if not isinstance(draft, Mapping) or draft.get("incident_id") != gate.incident_id:
        raise VerdictValidationError("verdict incident_id does not match the gate's incident")
    verdict = copy.deepcopy(dict(draft))
    claimed = verdict.get("decision")
    decision = _enforced_decision(str(claimed), gate, isinstance(verdict.get("fix"), Mapping))
    fixed = decision == STATUS_FIXED
    verify_ev = gate.last_verify.evidence_id if fixed else None
    verdict["decision"] = decision
    verdict["verify_evidence_id"] = verify_ev
    if gate.last_verify is not None:  # never the model's own summary
        verdict["verify"] = _verify_summary(gate)
    if not fixed:
        verdict["time_to_healthy_s"] = None
    verdict["evidence_ids"] = _cited_ids(verdict)
    validate_verdict(verdict)  # structure first: claims below are known-good dicts
    if claimed == STATUS_FIXED and not fixed:
        log.refusal(
            Reason.FIXED_STATUS_WITHOUT_VERIFY,
            tool=None,
            args={"claimed": STATUS_FIXED, "enforced": decision},
            summary=f"model said fixed; no passing verify; decision set to {decision}",
        )
    verdict["claims"] = _kept_claims(verdict["claims"], verify_ev, log)
    verdict["evidence_ids"] = _cited_ids({**verdict, "evidence_ids": []})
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
        else f"A change was applied but not verified, and the agent stopped ({detail}); "
        "a human should check it."
        if gate.writes_applied > 0
        else f"No decision before the agent stopped ({detail}); escalating to a human "
        "with the current cause set."
    )
    evidence = [ev, gate.last_verify.evidence_id] if resolved else [ev]
    draft = _hand_off_draft(
        gate, log.run_id, cause_set, coverage_level, [{"text": text, "evidence_ids": evidence}]
    )
    try:
        return finalize_verdict(draft, gate=gate, log=log)
    except VerdictValidationError:
        return finalize_verdict({**draft, "cause_set": []}, gate=gate, log=log)


def _hand_off_draft(
    gate: StopRuleGate,
    run_id: str,
    cause_set: list[dict[str, Any]],
    coverage_level: float,
    claims: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "incident_id": gate.incident_id,
        "run_id": run_id,
        "tier": "1",
        "decision": ASK_HUMAN,
        "cause_set": cause_set,
        "coverage_level": coverage_level,
        "fix": None,
        "gate": None,
        "approval": None,
        "verify": None,
        "claims": claims,
        "frontier_tokens": 0,
        "cost_usd_list_equiv": 0.0,
        "time_to_healthy_s": None,
        "evidence_ids": [],
    }


def emergency_verdict(
    *, gate: StopRuleGate, cause_set: list[dict[str, Any]], coverage_level: float
) -> dict:
    """Last-resort ask_human when nothing can be written to the run log (rule 6).

    It has no new evidence id to cite, so `claims` is empty. It goes through
    `finalize_verdict`, which writes to the log only for a `fixed` claim or decision, and
    an empty ask_human has neither. So this logs nothing.
    """
    draft = _hand_off_draft(gate, gate.log.run_id, cause_set, coverage_level, [])
    try:
        return finalize_verdict(draft, gate=gate, log=gate.log)
    except VerdictValidationError:
        return finalize_verdict({**draft, "cause_set": []}, gate=gate, log=gate.log)
