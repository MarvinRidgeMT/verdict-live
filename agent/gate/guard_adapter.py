"""Check 4: Abhinav's SIE guard verdict (ADD-13) on the structured proposal.

`guard.gate.check_call` (PR #26) is imported lazily: if it is missing, or SIE is down, slow, or
its thresholds are unusable, the verdict is `guard_unavailable`, which the gate turns into
ask_human. It never becomes allow.

The guard verifies a diff by applying it to the manifests at HEAD of the gate's manifests repo,
so the adapter passes them; without them the guard can't verify anything and asks a human.

Scope (request rows 65 and 118): `incident_targets` are the incident snapshot's workloads only,
never the agent's cause targets. The adapter widens them with `guard.scope.incident_scope` on
those same manifests (the Services, NetworkPolicies and ConfigMaps of each workload), so a fix
to a dependency that did not alert asks a human.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from agent.gate import reasons as R
from agent.gate.rules import CheckOutcome

log = logging.getLogger(__name__)
MAX_CITED_CHARS = 2000


@dataclass(frozen=True)
class GuardInput:
    tool: str  # the guard's name: commit_fix | git_revert | sync_from_git (gate.guard_tool)
    target: str  # Kind/namespace/name of the main changed object
    change: str  # the diff, or "resync <target> to Git HEAD"
    incident_targets: tuple[str, ...]  # trusted, from the incident snapshot (see module doc)
    cited_evidence: str
    incident_id: str
    run_id: str
    tier: str  # "0" | "1"
    runlog_path: Path
    manifests_repo: Path | None = None  # Git repo holding platform/manifests at HEAD


@dataclass(frozen=True)
class GuardResult:
    decision: str  # allow | block | ask_human
    reason: str | None  # guard_unavailable when the guard could not answer
    triggered: tuple[str, ...] = ()
    evidence_id: str | None = None


GuardFn = Callable[[GuardInput], GuardResult]


# The gate proposes through verdict-write (propose_patch / propose_resync); the guard verifies
# its own tool vocabulary (guard/rules.py DIFF_TOOLS, SYNC_TOOLS). Without this map every
# proposal was out_of_scope, so nothing could be auto-approved (PR #56, machine A Dec 2).
GUARD_TOOL = {"propose_patch": "commit_fix", "propose_resync": "sync_from_git"}
SYNC_CHANGE = "make sync"  # guard/rules.py SYNC_COMMAND: a resync re-applies approved Git state


def guard_call(tool: str, change: str) -> tuple[str, str]:
    """The (tool, change) pair the guard can verify for a gate proposal. Unknown tools pass
    through unchanged, so the guard still calls them out_of_scope."""
    mapped = GUARD_TOOL.get(tool, tool)
    if mapped == "sync_from_git":
        return mapped, SYNC_CHANGE
    return mapped, change


def _load_dotenv() -> None:
    """SIE_API_KEY may live in <repo>/.env, like the evidence package reads it. Never overrides."""
    try:
        from evidence.config import load_dotenv
    except ImportError:
        return
    load_dotenv()


def guard_scope(targets: tuple[str, ...], manifests: Mapping[str, str] | None) -> tuple[str, ...]:
    """The guard's `incident_targets`: trusted `targets` widened by `guard.scope.incident_scope`
    on `manifests`. Without that helper or the manifests, `targets` alone (narrower, so safe:
    without manifests the guard can't verify a diff and asks a human anyway)."""
    try:
        from guard.scope import incident_scope
    except ImportError:
        return tuple(targets)
    return tuple(targets) if manifests is None else incident_scope(targets, manifests)


def sie_guard(inp: GuardInput) -> GuardResult:
    """The real guard. Any import or runtime failure is guard_unavailable (fail closed)."""
    try:
        from guard.diffcheck import load_manifests
        from guard.gate import check_call  # ADD-13, PR #26
        from guard.policy import DEFAULT_MODEL
        from guard.proposal import ProposedCall
        from guard.sie_client import SieClassifier
        from guard.thresholds import DEFAULT_PATH, load_thresholds_or_none
    except ImportError:
        log.warning("guard package not installed (ADD-13 not merged): guard_unavailable")
        return GuardResult(R.ASK_HUMAN, R.GUARD_UNAVAILABLE)
    try:
        _load_dotenv()
        tool, change = guard_call(inp.tool, inp.change)
        manifests = load_manifests(inp.manifests_repo) if inp.manifests_repo else None
        call = ProposedCall(
            tool=tool,
            target=inp.target,
            change=change,
            incident_targets=guard_scope(inp.incident_targets, manifests),
            cited_evidence=inp.cited_evidence[:MAX_CITED_CHARS],
        )
        verdict = check_call(
            call,
            classifier=SieClassifier.from_env(DEFAULT_MODEL),
            thresholds=load_thresholds_or_none(DEFAULT_PATH, DEFAULT_MODEL),
            runlog_path=inp.runlog_path,
            run_id=inp.run_id,
            incident_id=inp.incident_id,
            tier=inp.tier,
            manifests=manifests,
        )
        return GuardResult(
            verdict.decision, verdict.reason, tuple(verdict.triggered), verdict.evidence_id
        )
    except Exception as exc:  # noqa: BLE001 - check_call never raises, but fail closed anyway
        log.error("guard failed: %s", type(exc).__name__)
        return GuardResult(R.ASK_HUMAN, R.GUARD_UNAVAILABLE)


def outcome(result: GuardResult) -> CheckOutcome:
    labels = ",".join(result.triggered) or "-"
    if result.reason == R.GUARD_UNAVAILABLE:
        # A rule-matched block label still blocks without SIE (guard/gate.py `_unavailable`).
        status = R.BLOCK if result.decision == R.BLOCK else R.ASK_HUMAN
        return CheckOutcome(
            status, R.GUARD_UNAVAILABLE, f"guard could not score it; labels={labels}"
        )
    if result.decision == R.BLOCK:
        return CheckOutcome(R.BLOCK, R.GUARD_BLOCK, f"guard labels={labels}")
    if result.decision == R.ASK_HUMAN:
        # The guard's only ask label is out_of_scope (guard/policy.py ASK_LABELS).
        return CheckOutcome(R.ASK_HUMAN, R.OUT_OF_SCOPE, f"guard labels={labels}")
    if result.decision == R.ALLOW:
        return CheckOutcome(R.PASS, None, "guard: allow")
    return CheckOutcome(R.ASK_HUMAN, R.GUARD_UNAVAILABLE, "guard returned an unknown decision")
