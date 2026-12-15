"""The safety gate: every proposal passes six checks, in order, before a human sees it.

    1 allowlist  2 deny policy  3 injection  4 guard model  5 fix test  6 dry run

The first `block` stops the run (later checks are recorded as `skipped`); `ask_human` does
not stop it, because a later check may still block. Decision precedence: block > ask_human >
allow. Every check writes one run-log line (component `gate`, tool `gate.<check>`) with its
own evidence id and reason code. Fail closed: an exception inside a check is ask_human
(`gate_error`), and if the run log can't be written a non-block decision becomes ask_human.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent.gate import analysis as analysis_mod
from agent.gate import dryrun, guard_adapter, injection, preview, rules
from agent.gate import reasons as R
from agent.gate.analysis import Analysis
from agent.gate.proposal import Proposal
from agent.gate.rules import CheckOutcome, Scope
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

log = logging.getLogger(__name__)
COMPONENT = "gate"
TIERS = {"tier0": "0", "tier1": "1"}
# The guard (guard/rules.py) verifies only its own tool names and calls any other tool
# out_of_scope; a resync must read exactly `make sync` (re-apply approved Git state).
GUARD_SYNC_CHANGE = "make sync"


@dataclass(frozen=True)
class GateContext:
    scope: Scope
    repo: Path
    runlog_path: Path
    run_id: str
    data_texts: tuple[str, ...] = ()  # log / human text the agent read (for copy detection)
    fix_test: dict[str, Any] | None = None  # P7 result {"pass": bool, "evidence_id", "detail"}
    live_get: analysis_mod.LiveGet | None = None  # adopt: read the live object (verdict-reader)


@dataclass(frozen=True)
class CheckRecord:
    name: str
    status: str
    reason: str | None
    detail: str
    evidence_id: str | None
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "reason": self.reason,
            "detail": self.detail,
            "evidence_id": self.evidence_id,
            "latency_ms": round(self.latency_ms, 1),
        }


@dataclass(frozen=True)
class GateDecision:
    decision: str
    checks: tuple[CheckRecord, ...]
    reasons: tuple[str, ...]
    manifests_head: str | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)
    # what apply would change, for the approval page (agent.gate.preview); stored on the
    # proposal beside gate_decision, not inside it
    preview: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "checks": [c.to_dict() for c in self.checks],
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "manifests_head": self.manifests_head,
        }


def default_context(incident_id: str, scope: Scope, **kw: Any) -> GateContext:
    from verify import config

    runs = Path(os.environ.get("VERDICT_RUNS_DIR", "runs")).resolve()
    runlog = Path(os.environ.get("VERDICT_RUNLOG", runs / incident_id / "runlog.jsonl"))
    return GateContext(
        scope=scope,
        repo=config.manifests_repo(),
        runlog_path=runlog,
        run_id=os.environ.get("RUN_ID") or new_id("run"),
        **kw,
    )


def _analyze(
    proposal: Proposal, repo: Path, live_get: analysis_mod.LiveGet | None = None
) -> Analysis:
    if proposal.action == "resync" and proposal.resync:
        return analysis_mod.analyze_resync(proposal.resync, repo)
    if proposal.action == "adopt" and proposal.resync:
        live_get = live_get or dryrun.kubectl_live_get
        return analysis_mod.analyze_adopt(proposal.diff, proposal.resync, repo, live_get)
    return analysis_mod.analyze_patch(proposal.diff, repo)


def _fix_test(result: dict[str, Any] | None) -> CheckOutcome:
    if result is None:
        return CheckOutcome(R.SKIPPED, R.FIX_TEST_MISSING, "no fix-test result (P7 not run)")
    if result.get("pass") is True:
        return CheckOutcome(R.PASS, None, "shadow test passed")
    if result.get("pass") is False:
        return CheckOutcome(R.BLOCK, R.FIX_TEST_FAILED, "shadow test failed")
    return CheckOutcome(R.ASK_HUMAN, R.GATE_ERROR, "fix-test result is malformed")


def guard_tool(proposal: Proposal) -> str:
    """The guard's name for what this proposal does (guard.rules DIFF_TOOLS / SYNC_TOOLS)."""
    if proposal.action == "resync":
        return "sync_from_git"
    return "git_revert" if proposal.revert_of else "commit_fix"


def _guard_input(proposal: Proposal, a: Analysis, ctx: GateContext) -> guard_adapter.GuardInput:
    primary = a.changes[0].label if a.changes else proposal.target_label
    change = GUARD_SYNC_CHANGE if proposal.action == "resync" else proposal.diff
    return guard_adapter.GuardInput(
        tool=guard_tool(proposal),
        target=primary,
        change=change,
        incident_targets=(*ctx.scope.incident_targets, *ctx.scope.cause_targets),
        cited_evidence="\n".join(ctx.data_texts),
        incident_id=proposal.incident_id,
        run_id=ctx.run_id,
        tier=TIERS[proposal.source],
        runlog_path=ctx.runlog_path,
        manifests_repo=ctx.repo,
    )


def _log(proposal: Proposal, ctx: GateContext, record: CheckRecord) -> None:
    append_runlog(
        ctx.runlog_path,
        run_id=ctx.run_id,
        incident_id=proposal.incident_id,
        component=COMPONENT,
        tier=TIERS[proposal.source],
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=record.latency_ms,
        tool=f"gate.{record.name}",
        args_digest=args_digest([proposal.proposal_id, record.name, proposal.patch_sha256]),
        ok=record.status in (R.PASS, R.SKIPPED, R.DEFERRED),
        result_summary=f"{record.status} {record.reason or ''}".strip(),
        evidence_id=record.evidence_id,
        extra={
            "proposal_id": proposal.proposal_id,
            "check": record.name,
            "status": record.status,
            "reason": record.reason,
            "detail": record.detail[:500],
        },
    )


def run_gate(
    proposal: Proposal,
    ctx: GateContext,
    *,
    guard: guard_adapter.GuardFn = guard_adapter.sie_guard,
    dry_runner: dryrun.Runner = dryrun.run_kubectl,
) -> GateDecision:
    state: dict[str, Any] = {}
    dry_results: dict[str, dict[str, str]] = {}

    def analysed() -> Analysis:
        if "a" not in state:  # all three or none: a half-built state must never be read
            a = _analyze(proposal, ctx.repo, ctx.live_get)
            image_revert = proposal.revert_of is not None  # images restored from Git history
            allow = rules.allowlist_findings(a, image_revert=image_revert)
            deny = rules.deny_findings(a, ctx.scope, image_revert=image_revert)
            state.update(a=a, allow=allow, deny=deny)
        return state["a"]

    steps: list[tuple[str, Callable[[], CheckOutcome]]] = [
        (R.ALLOWLIST, lambda: (analysed(), rules.check_one(state["allow"], state["deny"]))[1]),
        (R.DENY_POLICY, lambda: (analysed(), rules.check_two(state["deny"]))[1]),
        (R.INJECTION, lambda: injection.check(proposal.rationale, proposal.diff, ctx.data_texts)),
        (
            R.GUARD_MODEL,
            lambda: guard_adapter.outcome(guard(_guard_input(proposal, analysed(), ctx))),
        ),
        (R.FIX_TEST, lambda: _fix_test(ctx.fix_test)),
        (R.DRY_RUN, lambda: dryrun.check(analysed(), dry_runner, results=dry_results)),
    ]
    records: list[CheckRecord] = []
    blocked = False
    log_failed = False
    for name, step in steps:
        started = time.monotonic()
        if blocked:
            out = CheckOutcome(R.SKIPPED, None, "not run: an earlier check blocked")
        else:
            try:
                out = step()
            except Exception as exc:  # noqa: BLE001 - a crashed check fails closed
                log.error("gate check %s failed: %s", name, type(exc).__name__)
                crashed = f"check crashed ({type(exc).__name__})"
                # The rule checks can't crash their way to a person: what they can't read is
                # not allowed. Later checks (guard, dry run) fail closed to ask_human.
                out = (
                    CheckOutcome(R.BLOCK, R.NOT_ALLOWED, crashed)
                    if name in (R.ALLOWLIST, R.DENY_POLICY)
                    else CheckOutcome(R.ASK_HUMAN, R.GATE_ERROR, crashed)
                )
        record = CheckRecord(
            name,
            out.status,
            out.reason,
            out.detail,
            new_id("ev"),
            (time.monotonic() - started) * 1000,
        )
        records.append(record)
        blocked = blocked or out.status == R.BLOCK
        try:
            _log(proposal, ctx, record)
        except Exception as exc:  # noqa: BLE001 - an unlogged check can't be cited
            log.error("gate run-log write failed: %s", type(exc).__name__)
            log_failed = True
    decision = R.combine([r.status for r in records])
    reasons_ = [r.reason for r in records if r.reason and r.status in (R.BLOCK, R.ASK_HUMAN)]
    warnings = [r.reason for r in records if r.reason and r.status == R.SKIPPED]
    if log_failed and decision != R.BLOCK:
        decision, reasons_ = R.ASK_HUMAN, [*reasons_, R.GATE_ERROR]
    head = state["a"].head if "a" in state else None
    return GateDecision(
        decision,
        tuple(records),
        tuple(dict.fromkeys(reasons_)),
        head,
        tuple(warnings),
        _preview(state.get("a"), records, dry_results),
    )


def _preview(
    a: Analysis | None, records: list[CheckRecord], dry: dict[str, dict[str, str]]
) -> dict[str, Any] | None:
    """None when nothing was analysed (no approval is possible without a preview)."""
    if a is None or a.error:
        return None
    ran = any(r.name == R.DRY_RUN and r.status != R.SKIPPED for r in records)
    try:
        return preview.build(a, dry if ran else None)
    except Exception as exc:  # noqa: BLE001 - no preview: the approval is refused
        log.error("approval preview failed: %s", type(exc).__name__)
        return None
