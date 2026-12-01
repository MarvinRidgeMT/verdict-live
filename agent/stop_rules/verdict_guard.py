"""Build the final verdict.json (ADD-07 rule 1: "fixed" is a verify result, not an opinion).

`status` is computed here from the gate, never copied from the model:
  fixed                   the latest verify for this incident passed
  fix_applied_unverified  a write was applied, but no passing verify backs it
  no_fix_applied          no write was applied

A claim that says the incident is fixed/resolved/recovered must cite the passing verify's
evidence id, or it is dropped. Every downgrade and dropped claim is logged (rule 7).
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

# "fixed", "resolved", ... but not "not fixed", "not yet resolved", "isn't fixed",
# "unresolved" (the leading \b already excludes "un...").
FIXED_CLAIM_RE = re.compile(
    r"(?<!not )(?<!not yet )(?<!n't )\b(fixed|resolved|recovered|remediated|restored)\b",
    re.IGNORECASE,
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
    return FIXED_CLAIM_RE.search(text) is not None


def _status(gate: StopRuleGate) -> str:
    if gate.last_verify is not None and gate.last_verify.passed:
        return STATUS_FIXED
    return STATUS_UNVERIFIED if gate.writes_applied > 0 else STATUS_NO_FIX


def _kept_claims(
    claims: list[dict[str, Any]], verify_ev: str | None, log: GateLog
) -> list[dict[str, Any]]:
    kept = []
    for claim in claims:
        text = str(claim.get("text", ""))
        cites_pass = verify_ev is not None and verify_ev in claim.get("evidence_ids", [])
        if says_fixed(text) and not cites_pass:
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
    """Return a new, schema-valid verdict with `status` enforced. `draft` is not modified."""
    if draft.get("incident_id") != gate.incident_id:
        raise ValueError("verdict incident_id does not match the gate's incident")
    verdict = copy.deepcopy(dict(draft))
    status = _status(gate)
    if verdict.get("status") == STATUS_FIXED and status != STATUS_FIXED:
        log.refusal(
            Reason.FIXED_STATUS_WITHOUT_VERIFY,
            tool=None,
            args={"claimed": STATUS_FIXED, "enforced": status},
            summary=f"model said fixed; no passing verify; status set to {status}",
        )
    verify_ev = gate.last_verify.evidence_id if status == STATUS_FIXED else None
    verdict["status"] = status
    verdict["verify_evidence_id"] = verify_ev
    verdict["claims"] = _kept_claims(list(verdict.get("claims", [])), verify_ev, log)
    validate_verdict(verdict)
    return verdict
