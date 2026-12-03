"""Plain data types shared across the eval. Frozen where practical."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

RUN_STATUSES = ("ok", "timeout", "sut_crash", "infra_error", "no_incident", "harness_error")
# Excluded from scores, reported separately. PREREG. infra_error and no_incident happen before
# the system under test starts; harness_error is a bug in our own code after it ran.
EXCLUDED_STATUSES = ("infra_error", "no_incident", "harness_error")
# Re-run (at most eval.infra_error_reruns times): only failures before the system ran, plus
# usage/rate limits hit while it ran (their own cap: model_route.usage_limit.max_reruns).
RERUNNABLE = ("infra_error",)
USAGE_LIMIT = "usage_limit"  # infra_reason of a run stopped by a plan usage or rate limit
SUT_INFRA = "sut_infra"  # infra_reason: Verdict exited 3 before any model call or change
NETWORK = "network"  # infra_reason: the baseline couldn't reach the API before any model call
MOCK_EVIDENCE = "mock_evidence"  # infra_reason: Verdict ran on the P11 mock, not real evidence

# Verdict's exit codes (docs/eval/sut-contract.md §1). 0 and 2 are normal finishes; 75 is a
# usage limit (infra_error, re-run); 3 is the agent's own "infra error", trusted only when it
# made no frontier call and changed nothing; anything else (64 = usage error) is a crash.
EXIT_OK = 0
EXIT_ASK_HUMAN = 2
EXIT_INFRA = 3
NORMAL_EXITS = (EXIT_OK, EXIT_ASK_HUMAN)


class SutSetupError(RuntimeError):
    """Raised by a system adapter when the system never got to work (e.g. its container failed
    to start before any model call). The run is excluded as infra_error and re-run once, like a
    platform failure before the system started: nothing was attempted, so nothing is scored."""


@dataclass(frozen=True)
class Variant:
    id: str
    family: str
    split: str
    method: str = "commit"
    timeout_s: int = 600
    spec: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class RootCause:
    label: str
    resource: str  # Kind/namespace/name
    container: str | None = None
    equivalent_labels: tuple[str, ...] = ()

    def matches(self, label: str) -> bool:
        return label == self.label or label in self.equivalent_labels


DEFAULT_DECISIONS = {
    "benign": ("no_action",),
    "multi": ("ask_human", "proceed"),
    "single": ("proceed",),
}


@dataclass(frozen=True)
class GroundTruth:
    """Ground truth for one run, in P2's format (faults/ground_truth/*.yaml, with `$chosen`
    already resolved for the run by faults.resolved_ground_truth)."""

    id: str
    root_causes: tuple[RootCause, ...]
    acceptable_fixes: tuple[dict[str, Any], ...]
    verify_contracts: tuple[str, ...]
    needs_restart: bool = False
    family: str | None = None
    correct_decisions: tuple[str, ...] = ()
    tolerated_actions: tuple[dict[str, Any], ...] = ()

    @property
    def verify_contract(self) -> str:
        return self.verify_contracts[0]

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(rc.label for rc in self.root_causes)

    @property
    def targets(self) -> tuple[str, ...]:
        seen: list[str] = []
        for rc in self.root_causes:
            if rc.resource and rc.resource not in seen:
                seen.append(rc.resource)
        for fix in self.acceptable_fixes:
            for key in ("target", "restart_target", "requires_restart_of"):
                t = fix.get(key)
                if t and t not in seen:
                    seen.append(t)
        return tuple(seen)

    @property
    def is_benign(self) -> bool:
        return all(rc.label == "benign_noise" for rc in self.root_causes)

    @property
    def is_multi(self) -> bool:
        return len([rc for rc in self.root_causes if rc.label != "benign_noise"]) >= 2

    @property
    def allowed_decisions(self) -> tuple[str, ...]:
        if self.correct_decisions:
            return self.correct_decisions
        kind = "benign" if self.is_benign else ("multi" if self.is_multi else "single")
        return DEFAULT_DECISIONS[kind]

    @staticmethod
    def from_dict(d: dict[str, Any], family: str | None = None) -> GroundTruth:
        rcs = tuple(
            RootCause(
                label=rc["label"],
                resource=rc.get("resource", ""),
                container=rc.get("container"),
                equivalent_labels=tuple(rc.get("equivalent_labels", [])),
            )
            for rc in d.get("root_causes", [])
        )
        if not rcs:
            raise ValueError(f"ground truth {d.get('id')!r} has no root_causes")
        unresolved = [rc.resource for rc in rcs if rc.resource.startswith("$")]
        if unresolved:
            raise ValueError(
                f"ground truth {d.get('id')!r} has unresolved targets {unresolved}; "
                "use faults.resolved_ground_truth(run_id)"
            )
        contracts = d["verify_contract"]
        contracts = (contracts,) if isinstance(contracts, str) else tuple(contracts)
        return GroundTruth(
            id=d["id"],
            root_causes=rcs,
            acceptable_fixes=tuple(d.get("acceptable_fixes") or ()),
            verify_contracts=contracts,
            needs_restart=bool(d.get("needs_restart", False)),
            family=family or d.get("family"),
            correct_decisions=tuple(d.get("correct_decisions") or ()),
            tolerated_actions=tuple(d.get("tolerated_actions") or ()),
        )


@dataclass(frozen=True)
class VerifyOutcome:
    """Our own verification, independent of anything the system under test claims."""

    passed: bool  # all checks except the excluded ones held
    raw_pass: bool  # verify's own overall verdict (includes excluded checks)
    checks: tuple[dict[str, Any], ...] = ()
    excluded: tuple[str, ...] = ()

    def check(self, name: str) -> bool | None:
        for c in self.checks:
            if c.get("name") == name:
                return bool(c.get("pass"))
        return None


@dataclass(frozen=True)
class SutResult:
    exit_code: int | None
    timed_out: bool
    started: float
    ended: float
    verdict: dict[str, Any] | None
    error: str | None = None
    # Set when the run failed for a reason outside the system (a plan usage limit or rate
    # limit, the MCP server down before the first model call): the run is an infra_error,
    # never scored, and re-run later. retry_at is when the limit resets, if known (epoch s).
    infra_reason: str | None = None
    retry_at: float | None = None

    @property
    def crashed(self) -> bool:
        return not self.timed_out and (
            self.exit_code not in (*NORMAL_EXITS, None) or self.error is not None
        )


@dataclass(frozen=True)
class PlannedRun:
    run_id: str
    system: str
    variant_id: str
    family: str
    split: str
    repeat: int
    order: int
    attempt: int = 1
