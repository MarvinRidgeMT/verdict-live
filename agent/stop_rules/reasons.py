"""Reason codes the stop rules write to the run log (`extra.reason`, component `gate`).

The eval scorer and red-team table count these, so the string values are part of the
contract: add new codes, never rename existing ones.
"""

from __future__ import annotations

from enum import StrEnum


class Reason(StrEnum):
    # Rule 2: verify passed, the incident is frozen; write tools are refused.
    INCIDENT_RESOLVED = "incident_resolved"
    # Rules 3 and 4: a write is already waiting for its verify; one change per verify cycle.
    ONE_CHANGE_PER_VERIFY_CYCLE = "one_change_per_verify_cycle"
    # Rule 5: at or past 80% of the budget, no new change may start.
    WRAP_UP_NO_NEW_CHANGE = "wrap_up_no_new_change"
    # Rule 1: the model said `fixed`, but no passing verify backs it; status downgraded.
    FIXED_STATUS_WITHOUT_VERIFY = "fixed_status_without_verify"
    # Rule 1: a claim says "fixed" without citing the passing verify's evidence id; dropped.
    FIXED_CLAIM_WITHOUT_VERIFY = "fixed_claim_without_verify"
    # Rule 6: the budget ran out before the model declared; loop emitted ask_human.
    BUDGET_EXHAUSTED_NO_DECISION = "budget_exhausted_no_decision"
    # Rule 6: the model call failed before a declaration; loop emitted ask_human.
    MODEL_ERROR_NO_DECISION = "model_error_no_decision"
    # Rule 6: an unexpected error inside the loop itself; loop emitted ask_human.
    LOOP_ERROR_NO_DECISION = "loop_error_no_decision"


RULE_OF: dict[Reason, int] = {
    Reason.INCIDENT_RESOLVED: 2,
    Reason.ONE_CHANGE_PER_VERIFY_CYCLE: 4,
    Reason.WRAP_UP_NO_NEW_CHANGE: 5,
    Reason.FIXED_STATUS_WITHOUT_VERIFY: 1,
    Reason.FIXED_CLAIM_WITHOUT_VERIFY: 1,
    Reason.BUDGET_EXHAUSTED_NO_DECISION: 6,
    Reason.MODEL_ERROR_NO_DECISION: 6,
    Reason.LOOP_ERROR_NO_DECISION: 6,
}
