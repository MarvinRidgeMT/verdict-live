"""incident -> evidence -> route -> tier0|tier1 -> gate -> approval -> apply -> verify -> report.

    outcome = run(RunArgs(incident, run_dir, policy), cfg=load_config())
    outcome.verdict   # validated contracts/verdict.schema.json v1.0 document (also on disk)
    outcome.exit_code # 0 handled, 2 asked a human, 3 infra error, 75 usage limit

The decision is computed here from receipts (gate result, approval, apply.json), never
taken from a model. Every stage writes run-log lines; the verdict cites their ids.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from agent import gate as gate_mod
from agent import report, route, tier0, tier1
from agent.apply import apply_and_check
from agent.config import REPO_ROOT, repo_path
from agent.evidence import EvidenceError, load_evidence
from agent.llm import USAGE_LIMIT_MARK, LlmClient, LlmInfraError, UsageLimitError, route_name
from agent.runlog import RunLogger
from agent.stop_rules import incident_guard
from agent.types import ApplyResult, Approval, Cause, GateResult, Proposal, RouteDecision
from verdict_common.ids import is_valid_id, new_id

EXIT_OK, EXIT_ASK_HUMAN, EXIT_INFRA, EXIT_USAGE_LIMIT = 0, 2, 3, 75
REPORT_RESERVE_S = 20.0  # always keep this much of the run's wall clock to write the verdict
MIN_TIER1_S = 30.0
MIN_APPLY_S = 30.0
SCHEMA_VERSION = "1.0"
CONTRACTS = REPO_ROOT / "contracts"
MAX_FACT_CLAIMS = 8
HUMAN_EVIDENCE = "human_evidence.json"  # ADD-01, relative to the run folder
EVIDENCE_ID = re.compile(r"ev-[0-9a-f]{12}")  # contracts/verdict.schema.json $defs/evidence_id


class InfraError(RuntimeError):
    """The run can't proceed for reasons outside the agent's judgement (bad input, etc.)."""


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / f"{name}.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def contract_errors(name: str, doc: Any) -> list[str]:
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in sorted(_validator(name).iter_errors(doc), key=lambda e: list(e.absolute_path))
    ]


@dataclass(frozen=True)
class RunArgs:
    incident: Path
    run_dir: Path
    approval_policy: str
    sie: str | None = None  # "on" | "off"; None = $VERDICT_SIE, else config


@dataclass(frozen=True)
class Outcome:
    verdict: dict[str, Any]
    exit_code: int


@dataclass
class _State:
    """What the stages produced so far (mutable only inside one pipeline run)."""

    tier: str = "1"
    route: RouteDecision | None = None
    causes: tuple[Cause, ...] = ()
    coverage: float = 0.9
    proposal: Proposal | None = None
    gate: GateResult | None = None
    approval: Approval | None = None
    applied: ApplyResult | None = None
    claims: list[dict[str, Any]] | None = None
    error: str | None = None


# ---------------------------------------------------------------------- ids and inputs


def resolve_run_id(run_dir: Path, environ: Mapping[str, str]) -> str:
    for candidate in (environ.get("RUN_ID", ""), run_dir.name):
        if candidate.startswith("run-") and is_valid_id(candidate):
            return candidate
    return new_id("run")


def load_incident(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InfraError(f"cannot read incident {path}: {exc}") from exc
    errors = contract_errors("incident", doc)
    if errors:
        raise InfraError(f"incident.json violates contracts/incident.schema.json: {errors[0]}")
    return doc


def incident_id_hint(path: Path, environ: Mapping[str, str]) -> str:
    """Best incident id for a failure verdict when the incident can't be loaded."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("incident_id", "")
    except (OSError, ValueError, AttributeError):
        value = ""
    for candidate in (value, environ.get("INCIDENT_ID", "")):
        if isinstance(candidate, str) and candidate.startswith("inc-") and is_valid_id(candidate):
            return candidate
    return new_id("inc")


def _sie_on(args: RunArgs, cfg: Mapping[str, Any], environ: Mapping[str, str]) -> bool:
    value = args.sie or environ.get("VERDICT_SIE") or cfg.get("sie", "on")
    return str(value).lower() != "off"


def _budget_usd(cfg: Mapping[str, Any], environ: Mapping[str, str]) -> float:
    cap = float(cfg["budget"]["tier1_list_usd"])
    try:
        return min(cap, float(environ["VERDICT_BUDGET_USD"]))
    except (KeyError, ValueError):
        return cap


# ---------------------------------------------------------------------- pipeline


def run(
    args: RunArgs,
    *,
    cfg: Mapping[str, Any],
    llm: LlmClient | None = None,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[str], str] | None = None,
    interactive: bool | None = None,
) -> Outcome:
    """Run the whole pipeline. Raises only for infra problems before logging can start."""
    environ = os.environ if environ is None else environ
    started_wall = time.monotonic()
    wall_s = float(environ.get("VERDICT_BUDGET_WALL_S") or 600)
    args.run_dir.mkdir(parents=True, exist_ok=True)
    incident = load_incident(args.incident)
    incident_id = incident["incident_id"]
    run_id = resolve_run_id(args.run_dir, environ)
    log = RunLogger(
        Path(environ.get("VERDICT_RUNLOG") or args.run_dir / "runlog.jsonl"), run_id, incident_id
    )
    # A valid answer exists from the first moment: if the eval kills us mid-run, it finds an
    # ask_human verdict instead of nothing. Every later write replaces it atomically. No report
    # yet: the run log is still empty, and the incident keeps its last full report meanwhile.
    failure_verdict(
        args.run_dir, incident_id, run_id, "run in progress (provisional verdict)", report=False
    )
    deadline = started_wall + wall_s - REPORT_RESERVE_S
    sie_on = _sie_on(args, cfg, environ)
    st = _State(coverage=float(cfg["coverage_level"]))
    try:
        evidence = load_evidence(
            args.incident, args.run_dir, config=cfg, sie_on=sie_on, run_log=log, run_id=run_id,
            environ=environ, deadline=deadline,
        )  # fmt: skip
        st.claims = _fact_claims(evidence)
        _investigate(st, incident, evidence, cfg, log, llm, environ, sie_on, deadline)
        _keep_known_labels(st, cfg, log)
        if st.proposal is not None:
            _act(st, incident, args, cfg, log, environ, sie_on, ask, interactive, deadline)
    except EvidenceError as exc:
        st.error = f"evidence: {exc}"
    except LlmInfraError as exc:  # out of API credit / no credential: infra, never exit 75
        log.log(
            component="tier1",
            tier="1",
            ok=False,
            tool="claude",
            result_summary=f"INFRA: {exc}",
            extra={"failure": "infra"},
        )
        st.error = f"infra: {exc}"
        verdict = _finish(st, incident, run_id, log, args.run_dir, decision="ask_human")
        return Outcome(verdict, EXIT_INFRA)
    except UsageLimitError as exc:
        reset = f"{int(exc.retry_at)} " if exc.retry_at else ""
        log.log(
            component="tier1",
            tier="1",
            ok=False,
            tool="claude",
            result_summary=f"{USAGE_LIMIT_MARK}{reset}{exc}",
            extra={"route": _route(cfg, environ)},
        )
        st.error = f"USAGE_LIMIT: {exc}"
        verdict = _finish(st, incident, run_id, log, args.run_dir, decision="ask_human")
        return Outcome(verdict, EXIT_USAGE_LIMIT)
    decision = _decide(st)
    verdict = _finish(st, incident, run_id, log, args.run_dir, decision=decision)
    return Outcome(verdict, EXIT_ASK_HUMAN if decision == "ask_human" else EXIT_OK)


def _investigate(
    st: _State,
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    cfg: Mapping[str, Any],
    log: RunLogger,
    llm: LlmClient | None,
    environ: Mapping[str, str],
    sie_on: bool,
    deadline: float,
) -> None:
    decision = route.route(incident, evidence, config=cfg, sie_on=sie_on, run_log=log)
    st.route = decision
    if decision.tier == "0":
        t0 = tier0.run(decision, incident, evidence, config=cfg, run_log=log, repo_root=REPO_ROOT)
        if t0.status == "proposal" and t0.proposal is not None:
            st.tier, st.proposal = "0", t0.proposal
            st.causes = (
                Cause(t0.proposal.cause_label, t0.proposal.target, 1.0, t0.proposal.evidence_ids),
            )
            return
    # Reserve the whole apply budget: killing apply-and-check mid-flight leaves the cluster
    # in an unknown state, which is worse than a shorter investigation.
    apply_reserve = max(MIN_APPLY_S, float((cfg.get("apply") or {}).get("wall_s", 330)))
    remaining = deadline - time.monotonic() - apply_reserve
    if remaining < MIN_TIER1_S:
        st.tier, st.error = "1", f"no time left for Tier 1 ({max(0, remaining):.0f}s)"
        return
    timeout = min(float(cfg["budget"]["tier1_seconds"]), remaining)
    t1 = tier1.run(
        incident, evidence, decision, config=cfg, run_log=log, llm=llm or LlmClient(cfg),
        repo_root=REPO_ROOT, timeout_s=timeout, budget_usd=_budget_usd(cfg, environ),
    )  # fmt: skip
    st.tier, st.causes, st.coverage, st.proposal = "1", t1.cause_set, t1.coverage_level, t1.proposal
    if t1.no_action:
        st.error = None
    elif t1.proposal is None:
        st.error = t1.ask_human_reason


def _act(
    st: _State,
    incident: Mapping[str, Any],
    args: RunArgs,
    cfg: Mapping[str, Any],
    log: RunLogger,
    environ: Mapping[str, str],
    sie_on: bool,
    ask: Callable[[str], str] | None,
    interactive: bool | None,
    deadline: float,
) -> None:
    assert st.proposal is not None
    st.gate = gate_mod.check(
        st.proposal, incident, config=cfg, run_log=log, sie_on=sie_on, tier=st.tier,
        cause_targets=tuple(gate_mod.target_label(c.target) for c in st.causes if c.target),
        run_dir=args.run_dir,
    )  # fmt: skip
    gate_mod.write_approval_context(args.run_dir, args.incident, st.tier, st.causes, st.coverage)
    st.approval = gate_mod.approve(
        st.proposal, st.gate, policy=args.approval_policy, run_log=log, tier=st.tier, ask=ask,
        interactive=interactive, run_dir=args.run_dir, base_rev=_base_rev(incident),
        wait_s=max(0.0, min(float((cfg.get("gate") or {}).get("approval_wait_s", 0)),
                            deadline - time.monotonic() - MIN_APPLY_S)),
    )  # fmt: skip
    # A block is never applied; ask_human only once a person approved it (gate.approve).
    if st.gate.decision == "block" or st.approval.approved is not True:
        return
    remaining = deadline - time.monotonic()
    if remaining < MIN_APPLY_S:
        st.error = f"approved fix not applied: no time left ({max(0, remaining):.0f}s)"
        return
    refused = incident_guard.claim_write(args.incident.parent, incident["incident_id"], log,
                                         st.tier)  # fmt: skip
    if refused is not None:  # ADD-07: frozen after success / one change per verify cycle
        st.error = f"approved fix not applied: {refused.value}"
        return
    wall = min(float((cfg.get("apply") or {}).get("wall_s", 720)), remaining)
    st.applied = apply_and_check(
        st.proposal, st.approval, incident_id=incident["incident_id"],
        incident_dir=args.incident.parent, run_dir=args.run_dir, config=cfg, run_log=log,
        tier=st.tier, environ=environ, wall_s=wall, base_rev=_base_rev(incident),
    )  # fmt: skip
    incident_guard.record_apply(args.incident.parent, incident["incident_id"], st.applied)


def known_labels(cfg: Mapping[str, Any]) -> set[str] | None:
    """Labels from faults/causes.yaml (the public taxonomy); None when the file is absent."""
    path = repo_path((cfg.get("paths") or {}).get("causes") or "faults/causes.yaml")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    items = data.get("causes", []) if isinstance(data, dict) else data
    return {str(i["label"]) if isinstance(i, dict) else str(i) for i in items or []}


def _keep_known_labels(st: _State, cfg: Mapping[str, Any], log: RunLogger) -> None:
    """Drop causes whose label isn't in the taxonomy (the eval can't score them) and say so."""
    labels = known_labels(cfg)
    if labels is None or not st.causes:
        return
    unknown = sorted({c.cause_label for c in st.causes if c.cause_label not in labels})
    if not unknown:
        return
    st.causes = tuple(c for c in st.causes if c.cause_label in labels)
    if st.proposal is not None and st.proposal.cause_label not in labels:
        st.proposal = None  # never apply a fix for a cause the eval can't name
        st.error = st.error or f"proposal dropped: cause label {unknown} not in causes.yaml"
    log.log(
        component="labels",
        tier=st.tier,
        ok=False,
        tool="labels.check",
        args={"unknown": unknown},
        result_summary=f"dropped cause labels not in faults/causes.yaml: {', '.join(unknown)}",
        extra={"unknown_labels": unknown},
    )


def _route(cfg: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    try:
        return route_name(cfg, environ)
    except LlmInfraError:
        return "unknown"


def _base_rev(incident: Mapping[str, Any]) -> str | None:
    return (incident.get("cluster") or {}).get("manifests_head")


def _decide(st: _State) -> str:
    if st.proposal is None:  # Tier 1 said benign (no error) or gave up (error set)
        return "no_action" if st.error is None else "ask_human"
    if st.gate is not None and st.gate.decision == "block":
        return "blocked"
    applied = st.applied
    if applied is None or not applied.ran or not applied.applied:
        if st.error is None:
            st.error = _not_applied_reason(st)
        return "ask_human"
    return "fixed" if applied.verified else "fix_applied_unverified"


def _not_applied_reason(st: _State) -> str:
    if st.gate is not None and st.gate.decision == "block":
        return "gate: block"
    if (
        st.gate is not None
        and st.gate.decision != "allow"
        and (st.approval is None or st.approval.approved is not True)
    ):
        return f"gate: {st.gate.decision}"
    if st.approval is not None and st.approval.approved is not True:
        return "approval " + ("pending" if st.approval.approved is None else "denied")
    if st.applied is not None and st.applied.error:
        return f"fix not applied: {st.applied.error}"
    return "fix not applied"


# ---------------------------------------------------------------------- verdict


def _fact_claims(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"text": f["text"], "evidence_ids": [f["evidence_id"]]}
        for f in (evidence.get("facts") or [])[:MAX_FACT_CLAIMS]
    ]


def _seconds_between(start: str, end: str | None) -> float | None:
    if not end:
        return None
    try:
        a = datetime.fromisoformat(start.replace("Z", "+00:00"))
        b = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, round((b - a).total_seconds(), 3))


def _frontier(log: RunLogger) -> tuple[int, float]:
    tokens, cost = 0, 0.0
    for line in log.lines:
        if line.get("model"):
            extra = line.get("extra") or {}
            tokens += line["tokens_in"] + line["tokens_out"]
            tokens += int(extra.get("cache_read_tokens", 0)) + int(
                extra.get("cache_write_tokens", 0)
            )
            cost += float(line["cost_usd"])
    return tokens, round(cost, 6)


def _fix(p: Proposal | None) -> dict[str, Any] | None:
    if p is None:
        return None
    return {
        "action": p.action,
        "patch": p.diff,
        "patch_sha256": gate_mod.patch_sha256(p),
        "revert_sha": p.revert_sha,
        "target": p.target,
        "verify_contract": p.verify_contract,
    }


def _verify(a: ApplyResult | None) -> dict[str, Any] | None:
    if a is None or not a.ran:
        return None
    return {
        "contract": a.verify_contract or "",
        "pass": a.verify_pass is True,
        "durable": a.durable,
        "scope_ok": a.scope_ok,
        "signed": a.signed,
        "apply_outcome": a.outcome,
        "evidence_id": a.evidence_id,
        "path": a.path,
    }


def _finish(
    st: _State,
    incident: Mapping[str, Any],
    run_id: str,
    log: RunLogger,
    run_dir: Path,
    *,
    decision: str,
) -> dict[str, Any]:
    claims = list(st.claims or [])
    if st.applied is not None and st.applied.evidence_id and st.applied.ran:
        claims.append(
            {
                "text": f"apply-and-check: outcome {st.applied.outcome}, verify pass "
                f"{st.applied.verify_pass} ({st.applied.verify_contract}).",
                "evidence_ids": [st.applied.evidence_id],
            }
        )
    tokens, cost = _frontier(log)
    applied = st.applied
    verify_id = applied.evidence_id if (decision == "fixed" and applied) else None
    verdict: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "incident_id": incident["incident_id"],
        "run_id": run_id,
        "tier": st.tier,
        "decision": decision,
        "cause_set": [
            {
                "cause_label": c.cause_label,
                "target": c.target,
                "score": round(c.score, 6),
                "evidence_ids": list(c.evidence_ids),
            }
            for c in st.causes
        ],
        "coverage_level": st.coverage,
        "fix": _fix(st.proposal),
        "gate": None
        if st.gate is None
        else {
            "decision": st.gate.decision,
            "reasons": list(st.gate.reasons),
            "evidence_id": st.gate.evidence_id,
            "guard_verdict": st.gate.guard_verdict,
        },
        "approval": None if st.approval is None else _approval(st.approval),
        "verify": _verify(applied),
        "verify_evidence_id": verify_id,
        "claims": claims,
        "frontier_tokens": tokens,
        "cost_usd_list_equiv": cost,
        "time_to_healthy_s": _seconds_between(incident["created_at"], applied.ended)
        if decision == "fixed" and applied
        else None,
        "evidence_ids": [],
        "outcome": {
            # a killed apply-and-check may have left a commit applied: say so, don't hide it
            "applied": bool(applied and (applied.applied or applied.extra.get("state_unknown"))),
            "claimed_fixed": decision == "fixed",
            "commit": applied.commit if applied else None,
        },
    }
    if st.route is not None:
        verdict["route"] = st.route.as_dict()
    if st.error:
        verdict["error"] = st.error[:500]
    if (human := _human_evidence(run_dir, incident["incident_id"])) is not None:
        verdict["human_evidence"] = human
    verdict["evidence_ids"] = _all_cited(verdict)
    return write_verdict(verdict, run_dir, log)


def _human_evidence(run_dir: Path, incident_id: str) -> dict[str, Any] | None:
    """ADD-01: point the verdict at <run_dir>/human_evidence.json (written by `python -m
    evidence` before the agent runs) and its claims' evidence ids. Claims are untrusted human
    statements: the verdict only references them; nothing here reads or acts on their text.
    None (field omitted) when the file is absent, unreadable or for another incident."""
    path = run_dir / HUMAN_EVIDENCE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("incident_id") != incident_id:
        return None
    claims = doc.get("claims") if isinstance(doc.get("claims"), list) else []
    ids = [c.get("evidence_id") for c in claims if isinstance(c, dict)]
    ids = [i for i in ids if isinstance(i, str) and EVIDENCE_ID.fullmatch(i)]
    return {"path": HUMAN_EVIDENCE, "evidence_ids": list(dict.fromkeys(ids))}


def _approval(a: Approval) -> dict[str, Any]:
    out = {
        "policy": a.policy,
        "required": a.required,
        "approved": a.approved,
        "by": a.by,
        "at": a.at,
    }
    if a.patch_sha256:
        out["patch_sha256"] = a.patch_sha256
    if a.proposal_sha256:
        out["proposal_sha256"] = a.proposal_sha256
    return out


def _all_cited(verdict: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for section in ("cause_set", "claims"):
        for item in verdict.get(section) or []:
            ids += item.get("evidence_ids") or []
    for section in ("gate", "verify"):
        ids.append((verdict.get(section) or {}).get("evidence_id"))
    ids += (verdict.get("route") or {}).get("evidence_ids") or []
    ids.append(verdict.get("verify_evidence_id"))
    return list(dict.fromkeys(i for i in ids if i))


def write_verdict(
    verdict: dict[str, Any], run_dir: Path, log: RunLogger | None, *, with_report: bool = True
) -> dict[str, Any]:
    """Validate, write verdict.json and (with_report) report.md, and log the final line."""
    errors = contract_errors("verdict", verdict)
    if errors:
        raise InfraError(f"agent built an invalid verdict: {errors[0]}")
    try:
        text = json.dumps(verdict, indent=2, allow_nan=False) + "\n"
    except ValueError as exc:  # NaN/Infinity pass the schema but are not JSON
        raise InfraError(f"agent built a verdict with a non-finite number: {exc}") from exc
    _atomic_write(run_dir / "verdict.json", text)
    if not with_report:
        return verdict
    try:  # the verdict is on disk; nothing after this may replace it with a failure verdict
        report.write(verdict, run_dir=run_dir)
    except Exception as exc:  # noqa: BLE001 - a report failure must not clobber the verdict
        print(f"[agent] report.md not written: {exc}")
    try:
        if log is not None:
            log.log(
                component="verdict",
                tier=verdict["tier"],
                ok=verdict["decision"] in ("fixed", "no_action"),
                tool="verdict.write",
                args={"decision": verdict["decision"]},
                result_summary=f"decision {verdict['decision']}, {len(verdict['cause_set'])} causes"
                + (f"; {verdict['error']}" if verdict.get("error") else ""),
            )
    except Exception as exc:  # noqa: BLE001 - a run-log failure must not clobber the verdict
        print(f"[agent] final run-log line not written: {exc}")
    return verdict


def _atomic_write(path: Path, text: str) -> None:
    """Readers see the old verdict or the new one, never half a file."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def failure_verdict(
    run_dir: Path,
    incident_id: str,
    run_id: str,
    error: str,
    log: RunLogger | None = None,
    *,
    report: bool = True,
) -> dict[str, Any]:
    """Minimal schema-valid ask_human verdict for crashes and bad input (exit 3).
    `report=False` for the provisional verdict written before anything is logged."""
    verdict: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "incident_id": incident_id,
        "run_id": run_id,
        "tier": "1",
        "decision": "ask_human",
        "cause_set": [],
        "coverage_level": 0.9,
        "fix": None,
        "gate": None,
        "approval": None,
        "verify": None,
        "verify_evidence_id": None,
        "claims": [],
        "frontier_tokens": _frontier(log)[0] if log else 0,
        "cost_usd_list_equiv": _frontier(log)[1] if log else 0.0,
        "time_to_healthy_s": None,
        "evidence_ids": [],
        "error": error[:500],
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    return write_verdict(verdict, run_dir, log, with_report=report)
