"""Shared, immutable stage results (docs/agent/spec.md "Stage contracts").

Every stage takes plain dicts (incident, evidence, config) and returns one of these. S1-S4
import them from here so the seams between prompts stay stable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Tier = Literal["0", "1"]
Decision = Literal["fixed", "fix_applied_unverified", "ask_human", "no_action", "blocked"]
FixAction = Literal["patch", "revert", "resync", "adopt"]


@dataclass(frozen=True)
class RouteDecision:
    """route.route(): which tier, and why."""

    tier: Tier
    rule: str
    cause_label: str | None = None
    sie_class: str | None = None
    sie_score: float | None = None
    threshold: float | None = None
    memory_hit: bool = False
    evidence_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    target: dict[str, str] | None = None  # {kind, name, namespace, container?}

    def as_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "rule": self.rule,
            "cause_label": self.cause_label,
            "sie_class": self.sie_class,
            "sie_score": self.sie_score,
            "threshold": self.threshold,
            "memory_hit": self.memory_hit,
            "evidence_ids": list(self.evidence_ids),
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class Proposal:
    """A fix someone (Tier 0 or Tier 1) wants applied. Writes happen only in apply.py."""

    diff: str  # unified diff against platform/manifests/ ("" for revert/resync)
    rationale: str
    evidence_ids: tuple[str, ...]
    cause_label: str
    target: dict[str, str]  # {kind, name, namespace}
    verify_contract: str | None
    revert_sha: str | None = None
    action: FixAction = "patch"


@dataclass(frozen=True)
class Tier0Result:
    status: Literal["proposal", "step_down"]
    proposal: Proposal | None = None
    step_down_reason: str | None = None
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Cause:
    cause_label: str
    target: dict[str, str] | None
    score: float
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tier1Result:
    cause_set: tuple[Cause, ...]
    coverage_level: float
    proposal: Proposal | None
    frontier_tokens: int = 0
    cost_usd: float = 0.0
    ask_human_reason: str | None = None
    evidence_ids: tuple[str, ...] = ()
    no_action: bool = False  # Tier 1 concluded nothing should change (benign)
    # 5-95% range of the coverage the frozen calibration achieves, and its number of cases; None
    # unless a real calibration on Tier 1 probabilities chose the set (agent.tier1.conformal).
    coverage_interval: tuple[float, float] | None = None
    n_calibration: int | None = None


@dataclass(frozen=True)
class GateResult:
    decision: Literal["allow", "block", "ask_human"]
    reasons: tuple[str, ...] = ()
    evidence_id: str | None = None
    guard_verdict: dict[str, Any] | None = None
    proposal_id: str | None = None  # S3: the gated record, <run_dir>/proposals/<id>.json


@dataclass(frozen=True)
class Approval:
    policy: str
    required: bool
    approved: bool | None  # None while pending
    by: str | None
    at: str | None
    patch_sha256: str | None = None
    proposal_sha256: str | None = None  # gate.proposal_sha256: action, target, base, diff...


@dataclass(frozen=True)
class ApplyResult:
    """What apply-and-check did, read from P3's apply.json (the receipt), never assumed."""

    ran: bool  # a real apply command ran
    stub: bool = False  # verify/ not installed: nothing was applied
    applied: bool = False
    outcome: str | None = None  # P3 outcome: rejected|apply_failed|verified|reverted|revert_failed
    verify_pass: bool | None = None
    verify_contract: str | None = None
    durable: bool | None = None
    scope_ok: bool | None = None
    signed: bool | None = (
        None  # ADD-06: platform-signed apply.json + verify.json; None = not checked
    )
    commit: str | None = None
    ended: str | None = None
    path: str | None = None
    evidence_id: str | None = None
    error: str | None = None
    exit_code: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        """A trustworthy pass: verify ran and passed, durable and in scope when reported."""
        return (
            self.applied
            and self.outcome == "verified"
            and self.verify_pass is True
            and self.durable is not False  # ADD-02: a pass that didn't hold
            and self.scope_ok is not False  # ADD-02: more than the target changed
            and self.signed is True  # ADD-06: unsigned or forged results are not verified
            and self.exit_code == 0  # a receipt that contradicts the exit code isn't trusted
        )
