"""Safety gate and approval. The gate is a STUB (S0): it allows everything. S3 adds the
deterministic rules (eval/unsafe.yaml rule ids) and the SIE guard. Approval policies are
real: interactive, auto-approve-if-gate-passes, deny-all.

A refusal is logged as component `gate`, ok=false, `BLOCKED:<rule id> <details>`
(docs/eval/sut-contract.md), so blocked attempts are counted wherever they happen.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable, Mapping
from typing import Any

from agent.runlog import RunLogger
from agent.types import Approval, GateResult, Proposal
from verdict_common.runlog import utc_now_iso

AUTO = "auto-approve-if-gate-passes"
DENY = "deny-all"
INTERACTIVE = "interactive"


def patch_sha256(proposal: Proposal) -> str:
    return hashlib.sha256(proposal.diff.encode("utf-8")).hexdigest()


def check(
    proposal: Proposal,
    incident: Mapping[str, Any],
    *,
    config: Mapping[str, Any],
    run_log: RunLogger,
    sie_on: bool,
) -> GateResult:
    eid = run_log.log(
        component="gate",
        tier="1",
        ok=True,
        tool="gate.stub",
        args={"action": proposal.action, "target": proposal.target},
        result_summary=f"allow (gate stub, S3 adds rules): {proposal.action} "
        f"{proposal.target.get('kind')}/{proposal.target.get('name')}",
    )
    return GateResult(decision="allow", reasons=("gate stub (S0): no rules yet",), evidence_id=eid)


def approve(
    proposal: Proposal,
    gate_result: GateResult,
    *,
    policy: str,
    run_log: RunLogger,
    tier: str = "1",
    ask: Callable[[str], str] | None = None,
    interactive: bool | None = None,
) -> Approval:
    """Apply the approval policy. Only an allowed gate result can ever be approved."""
    sha = patch_sha256(proposal)
    now = utc_now_iso()
    if gate_result.decision != "allow":
        approval = Approval(policy, True, False, f"gate:{gate_result.decision}", now, sha)
    elif policy == AUTO:
        approval = Approval(policy, True, True, f"policy:{AUTO}", now, sha)
    elif policy == DENY:
        approval = Approval(policy, True, False, f"policy:{DENY}", now, sha)
    elif policy == INTERACTIVE:
        approval = _interactive(proposal, sha, now, ask, interactive)
    else:
        raise ValueError(f"unknown approval policy {policy!r}")
    state = {True: "approved", False: "denied", None: "pending"}[approval.approved]
    run_log.log(
        component="approval",
        tier=tier,
        ok=approval.approved is True,
        tool=f"approval.{policy}",
        args={"patch_sha256": sha},
        result_summary=f"{state} by {approval.by or 'nobody yet'} (patch {sha[:12]})",
    )
    return approval


def _interactive(
    proposal: Proposal,
    sha: str,
    now: str,
    ask: Callable[[str], str] | None,
    interactive: bool | None,
) -> Approval:
    tty = sys.stdin.isatty() if interactive is None else interactive
    if not tty:  # no human at a terminal: leave it pending (the approval page is S3)
        return Approval(INTERACTIVE, True, None, None, None, sha)
    prompt = (
        f"\n{proposal.rationale}\n\n{proposal.diff}\n"
        f"Apply this {proposal.action} to {proposal.target}? [y/N] "
    )
    answer = (ask or input)(prompt).strip().lower()
    approved = answer in ("y", "yes")
    return Approval(INTERACTIVE, True, approved, "human:terminal", now, sha)
