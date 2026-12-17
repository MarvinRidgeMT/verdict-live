"""Tier 1 end to end: investigate -> check -> exact search -> conformal -> Skeptic -> fix.

`run(...)` is the stage the pipeline calls (S0's contract) and returns `agent.types.Tier1Result`.
Tier 1 never applies anything; the pipeline's gate, approval and apply-and-check do, and the
pipeline sets `fixed` only from the verify receipt (ADD-07 rule 1). Inside Tier 1:

- a clock line opens every prompt; at 80% of time, turns or list-price no new change is
  proposed (refusal `wrap_up_no_new_change`) and the current cause set goes to a human;
- budget exhaustion, a model error or an unexpected error never ends silently: the result is
  ask_human with the current cause set, and a `gate` refusal line records why (rule 6/7);
- the Skeptic runs at most once, and a refutation is logged as a self-correction.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from agent.config import repo_path
from agent.llm import LlmInfraError, UsageLimitError
from agent.runlog import RunLogger
from agent.stop_rules.gate import StopRuleGate
from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.reasons import RULE_OF, Reason
from agent.tier1 import evidence_facts as ef
from agent.tier1 import fix, skeptic
from agent.tier1.cause_search import (
    Candidate,
    CauseSetResult,
    DecideScore,
    build_candidates,
    decide,
    inclusion_probs,
    search,
)
from agent.tier1.clock import Tier1Clock
from agent.tier1.conformal import ConformalOut, conformal_set, key_text
from agent.tier1.depgraph import DepGraph
from agent.tier1.investigate import READ_TOOLS, AskHuman, Tier1Context, investigate
from agent.tier1.llm_port import LlmClient
from agent.tier1.model import Hypothesis
from agent.tier1.observe import CheckResult, Telemetry, check
from agent.tier1.settings import settings_from_config
from agent.tier1.taxonomy import labels as taxonomy_labels
from agent.tier1.taxonomy import load_taxonomy
from agent.tier1.telemetry import make_telemetry, reader_kubeconfig, selector_lookup
from agent.types import Cause, Proposal, RouteDecision, Tier1Result

APPLY_FIX = "apply_fix"
SEARCH_INPUT = "tier1_search_input.json"
PROBS_FILE = "tier1_probs.json"  # what evidence.calibrate fit-tier1 calibrates on (train runs)


@dataclass
class _State:
    """What Tier 1 knows so far, so any exit can hand over the latest cause set."""

    ctx: Tier1Context
    clock: Tier1Clock
    gate: StopRuleGate
    candidates: list[Candidate] = field(default_factory=list)
    result: CauseSetResult | None = None
    conformal: ConformalOut | None = None  # carries n and the coverage range past cause_search
    evidence_ids: list[str] = field(default_factory=list)


def _target_dict(target: str) -> dict[str, str] | None:
    parts = target.split("/")
    if len(parts) != 3 or not all(parts):
        return None
    return {"kind": parts[0], "namespace": parts[1], "name": parts[2]}


def _causes(st: _State) -> tuple[Cause, ...]:
    if st.result is None:
        return ()
    by_key = {c.key: c for c in st.candidates}
    fallback = tuple(st.evidence_ids[:1])
    out = []
    for c in st.result.causes:
        cand = by_key.get((c.cause_label, c.target))
        cited = tuple(sorted(cand.supporting)) if cand and cand.supporting else fallback
        out.append(Cause(c.cause_label, _target_dict(c.target), min(1.0, c.probability), cited))
    return tuple(out)


def _result(
    st: _State, proposal: Proposal | None = None, reason: str | None = None, no_action: bool = False
) -> Tier1Result:
    coverage = st.result.coverage_level if st.result else st.ctx.settings.coverage
    conf = st.conformal if st.result else None
    return Tier1Result(
        cause_set=_causes(st),
        coverage_level=coverage,
        coverage_interval=conf.coverage_interval if conf else None,
        n_calibration=conf.n_calibration if conf and conf.coverage_interval else None,
        proposal=proposal,
        frontier_tokens=st.clock.tokens,
        cost_usd=st.clock.spent_usd,
        ask_human_reason=reason,
        evidence_ids=tuple(dict.fromkeys(st.evidence_ids)),
        no_action=no_action,
    )


def _escalate(st: _State, reason: Reason, detail: str) -> Tier1Result:
    try:
        ev = st.ctx.gatelog.refusal(reason, tool=None, args={"detail": detail}, summary=detail)
        st.evidence_ids.append(ev)
    except Exception:  # a failing run log must not turn a hand-off into a crash
        pass
    return _result(st, reason=f"{reason.value}: {detail}")


def _add_tool_facts(st: _State) -> None:
    """Tool results the model saw (and may cite) join the facts the search scores."""
    known = {f.evidence_id for f in st.ctx.facts}
    extra = [f for f in ef.facts_from_runlog(st.ctx.run_log.path) if f.evidence_id not in known]
    if extra:
        st.ctx = replace(st.ctx, facts=st.ctx.facts + tuple(extra))


def _checks(st: _State, hyps: tuple[Hypothesis, ...], t: Telemetry) -> list[list[CheckResult]]:
    out: list[list[CheckResult]] = []
    for h in hyps:
        results = []
        for obs in h.predicted_observations:
            r = check(obs, t)
            st.ctx.gatelog.event(
                "tier1.observe",
                tool=obs.kind,
                args=obs.model_dump(by_alias=True, mode="json"),
                ok=True,
                summary=f"{r.verdict}: {r.detail}",
                extra={"verdict": r.verdict, "query": r.query},
            )
            results.append(r)
        out.append(results)
    return out


def _rank(st: _State) -> CauseSetResult:
    ctx = st.ctx
    found = search(st.candidates, ctx.alerting, len(ctx.facts), ctx.graph, ctx.settings)
    probs = inclusion_probs(found.ranked, ctx.settings.temperature)
    _save_probs(probs, ctx.run_log.path.parent)
    conf = conformal_set(probs, ctx.settings.coverage, ctx.settings.stub_threshold)
    result = decide(found, probs, conf)
    top = [
        {"set": [f"{c.cause_label}@{c.target}" for c in s.members], "final": round(s.final, 4)}
        for s in found.ranked[:5]
    ]
    st.evidence_ids.append(
        ctx.gatelog.event(
            "tier1.cause_search",
            tool="search",
            args={"n": len(st.candidates)},
            ok=True,
            summary=f"{result.decision}: {result.reason}",
            extra={
                "decision": result.decision,
                "top_sets": top,
                "n_enumerated": found.n_enumerated,
                "n_ineligible": found.n_ineligible,
                "stub": result.stub,
                "calibrated": result.calibrated,
                "members": [list(k) for k in conf.members],
                "n_calibration": conf.n_calibration,
                "coverage_interval": list(conf.coverage_interval or ()) or None,
            },
        )
    )
    st.result, st.conformal = result, conf
    return result


def _save_probs(probs: dict, run_dir: Path) -> None:
    """The inclusion probabilities handed to the conformal step, keyed "label@Kind/ns/name".
    Written on every Tier 1 run (stub or real) so train runs can calibrate the conformal set."""
    doc = {"probs": {key_text(k): round(float(p), 6) for k, p in probs.items()}}
    (run_dir / PROBS_FILE).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def _save_search_input(st: _State, run_dir: Path) -> None:
    """What the weight fit (eval, train runs only) needs; no labels, nothing from faults/."""
    doc = {
        "alerting": sorted(st.ctx.alerting),
        "n_evidence": len(st.ctx.facts),
        "candidates": [
            {
                "cause_label": c.cause_label,
                "target": c.target,
                "service": c.service,
                "supporting": sorted(c.supporting),
                "contradicting": sorted(c.contradicting),
                "checks": [r.verdict for r in c.checks],
                "decide_score": c.decide_score,
                "source": c.source,
            }
            for c in st.candidates
        ],
    }
    (run_dir / SEARCH_INPUT).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def _skeptic_round(st: _State, llm: LlmClient, t: Telemetry) -> str | None:
    """One Skeptic round; returns an ask_human reason if the answer can't stand."""
    top = next(
        c
        for c in st.candidates
        if c.key == (st.result.causes[0].cause_label, st.result.causes[0].target)
    )
    outcome = skeptic.challenge(st.ctx, llm, st.clock, top, t)
    st.evidence_ids.append(outcome.evidence_id)
    if not outcome.refuted:
        return None
    st.candidates = [c for c in st.candidates if c.key != top.key]
    result = _rank(st)
    new_top = result.causes[0] if result.causes else None
    st.evidence_ids.append(
        st.ctx.gatelog.event(
            "tier1.skeptic",
            tool="self_correction",
            args={"dropped": list(top.key)},
            ok=True,
            summary=f"Skeptic refuted {top.cause_label}; new decision {result.decision}",
            extra={
                "event": "self_correction",
                "dropped": f"{top.cause_label}@{top.target}",
                "new_top": f"{new_top.cause_label}@{new_top.target}" if new_top else None,
                "refuted": [{"cause": top.cause_label, "reason": outcome.reason}],
            },
        )
    )
    if result.decision == "proceed":
        cand = next(c for c in st.candidates if c.key == (new_top.cause_label, new_top.target))
        if cand.count("true") == 0:
            return "self-corrected cause is unconfirmed by any check"
    return None


def _proceed(
    st: _State, llm: LlmClient, t: Telemetry, repo_root: Path, hits: tuple[str, ...]
) -> Tier1Result:
    if not st.clock.wrap_up:
        problem = _skeptic_round(st, llm, t)
        if problem:
            return _result(st, reason=problem)
        if st.result.decision != "proceed":
            return _decided(st)
    if not st.gate.check(
        APPLY_FIX, {"cause": list(st.result.best_set)}, wrap_up=st.clock.wrap_up
    ).allowed:
        return _result(
            st, reason=f"wrap up ({st.clock.wrap_up_reason()}): cause set handed to a human"
        )
    top = st.result.causes[0]
    cause = next(c for c in st.candidates if c.key == (top.cause_label, top.target))
    proposal = fix.propose(st.ctx, llm, st.clock, cause, repo_root, hits, telemetry=t)
    if isinstance(proposal, AskHuman):
        return _result(st, reason=f"{proposal.reason}: {proposal.detail}")
    return _result(st, proposal=proposal)


def _decided(st: _State) -> Tier1Result:
    r = st.result
    if r.decision == "no_action":
        return _result(st, no_action=True)
    if r.causes and r.causes[0].cause_label == "unknown":
        return _result(st, reason=f"unknown: {r.reason}")
    return _result(st, reason=f"{len(r.causes)} causes in the conformal set: a human decides")


def _run(
    st: _State, llm: LlmClient, t: Telemetry, repo_root: Path, decide_scores, hits: tuple[str, ...]
) -> Tier1Result:
    if st.clock.exhausted:
        return _escalate(st, Reason.BUDGET_EXHAUSTED_NO_DECISION, "no budget left for Tier 1")
    found = investigate(st.ctx, llm, st.clock)
    if isinstance(found, AskHuman):
        if found.reason == "budget_exhausted":
            return _escalate(st, Reason.BUDGET_EXHAUSTED_NO_DECISION, found.detail)
        if found.reason == "model_error":
            return _escalate(st, Reason.MODEL_ERROR_NO_DECISION, found.detail)
        return _result(st, reason=f"{found.reason}: {found.detail[:200]}")
    _add_tool_facts(st)
    checks = _checks(st, found.hypotheses, t)
    st.candidates, notes = build_candidates(
        list(found.hypotheses),
        checks,
        decide_scores,
        list(st.ctx.facts),
        st.ctx.graph,
        st.ctx.alerting,
        st.ctx.settings,
        selector_lookup(t),
        known_labels=taxonomy_labels(st.ctx.taxonomy),
    )
    if notes:
        st.ctx.gatelog.event(
            "tier1.cause_search",
            tool="candidates",
            args={},
            ok=True,
            summary="; ".join(notes),
            extra={"notes": notes[:20]},
        )
    _save_search_input(st, st.ctx.run_log.path.parent)
    if _rank(st).decision != "proceed":
        return _decided(st)
    return _proceed(st, llm, t, repo_root, hits)


READ_SERVER = "verdict-read"
READ_ONLY_MCP = "tier1-read-mcp.json"


def _read_only_mcp(source: Path, run_dir: Path, gatelog: GateLog) -> Path | None:
    """A copy of the MCP config with only the read server: .mcp.json also defines
    verdict-write (S3), and Tier 1 must never be handed a write server (plan R1)."""
    servers = json.loads(source.read_text(encoding="utf-8")).get("mcpServers") or {}
    if READ_SERVER not in servers:
        gatelog.event(
            "tier1.investigate",
            tool="mcp_config",
            args={"servers": sorted(servers)},
            ok=False,
            summary="no verdict-read server: investigating without tools",
        )
        return None
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / READ_ONLY_MCP
    doc = {"mcpServers": {READ_SERVER: servers[READ_SERVER]}}
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return path


def _context(incident, evidence, config, run_log, repo_root, timeout_s, budget_usd):
    settings = settings_from_config(config)
    overrides = {}
    if timeout_s is not None:
        overrides["budget_s"] = max(1.0, float(timeout_s))
    if budget_usd is not None:
        overrides["budget_usd"] = float(budget_usd)
    if overrides:
        from dataclasses import replace

        settings = replace(settings, **overrides)
    graph = DepGraph.load_pinned()
    incident_id = run_log.incident_id or incident["incident_id"]
    gatelog = GateLog(run_log.path, run_log.run_id, incident_id)
    # Evidence facts (SIE) first, plus the incident's own alerts, pods, events and commits:
    # the evidence alone can be thin (the SIE mock gives 1-2 facts).
    facts = ef.facts_from_evidence_json(dict(evidence), graph.services)
    facts = (facts + ef.facts_from_incident(dict(incident), graph.services, gatelog))[
        : ef.MAX_FACTS
    ]
    paths = config.get("paths") or {}
    mcp_path = repo_root / paths["mcp_config"] if paths.get("mcp_config") else None
    if mcp_path is not None and not mcp_path.exists():
        gatelog.event(
            "tier1.investigate",
            tool="mcp_config",
            args={"path": str(mcp_path)},
            ok=False,
            summary="no verdict-read MCP config: investigating from evidence only, without tools",
        )
        mcp_path = None
    reader = repo_path(paths.get("reader_kubeconfig") or "")  # the same rule as agent.llm
    if mcp_path is not None and not reader.is_file():
        gatelog.event(
            "tier1.investigate",
            tool="reader_kubeconfig",
            args={"path": str(reader)},
            ok=False,
            summary="no reader kubeconfig (make kubeconfigs): investigating without tools",
        )
        mcp_path = None
    if mcp_path is not None:
        mcp_path = _read_only_mcp(mcp_path, run_log.path.parent, gatelog)
    # agent.llm.run_claude rewrites the config per call (uv --directory, the run's log, the
    # reader kubeconfig) so verdict-read starts from claude -p's empty working dir (S0).
    ctx = Tier1Context(
        incident_id=incident_id,
        run_id=run_log.run_id,
        incident=dict(incident),
        facts=tuple(facts),
        alerting=ef.alerting_services(incident, graph.services),
        taxonomy=load_taxonomy(repo_root / paths.get("causes", "faults/causes.yaml")),
        graph=graph,
        settings=settings,
        gatelog=gatelog,
        run_log=run_log,
        mcp_config=mcp_path,
        read_tools=READ_TOOLS if mcp_path is not None else (),
    )
    decide_scores = [DecideScore(*d) for d in ef.decide_scores(dict(evidence), graph.services)]
    return ctx, decide_scores


def run(
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    route_decision: RouteDecision,
    *,
    config: Mapping[str, Any],
    run_log: RunLogger,
    llm: LlmClient,
    repo_root: Path,
    timeout_s: float | None = None,
    budget_usd: float | None = None,
    telemetry: Telemetry | None = None,
    runbook_hits: tuple[str, ...] = (),
) -> Tier1Result:
    try:
        ctx, decide_scores = _context(
            incident, evidence, config, run_log, repo_root, timeout_s, budget_usd
        )
        st = _State(
            ctx,
            Tier1Clock(ctx.settings),
            StopRuleGate(
                ctx.incident_id,
                write_tools=frozenset({APPLY_FIX}),
                read_tools=frozenset(),
                log=ctx.gatelog,
            ),
        )
        t = (
            telemetry
            if telemetry is not None
            else make_telemetry(repo_root, kubeconfig=reader_kubeconfig(config, repo_root))
        )
    except (UsageLimitError, LlmInfraError):
        raise
    except Exception as exc:  # bad config/incident/taxonomy/budgets: still a decision (rule 6)
        return _setup_failure(config, run_log, exc)
    try:
        return _run(st, llm, t, repo_root, decide_scores, tuple(runbook_hits))
    except (UsageLimitError, LlmInfraError):
        raise  # the pipeline records the run as an infrastructure error
    except Exception as exc:  # never end without a decision (ADD-07 rule 6)
        return _escalate(st, Reason.LOOP_ERROR_NO_DECISION, f"{type(exc).__name__}: {exc}"[:200])


def _setup_failure(config: Mapping[str, Any], run_log: RunLogger, exc: Exception) -> Tier1Result:
    detail = f"{type(exc).__name__}: {exc}"[:200]
    reason = Reason.LOOP_ERROR_NO_DECISION
    ids: tuple[str, ...] = ()
    try:
        ids = (
            run_log.log(
                component="gate",
                tier="1",
                ok=False,
                tool=None,
                args={"detail": detail},
                result_summary=detail,
                extra={"reason": reason.value, "rule": RULE_OF[reason]},
            ),
        )
    except Exception:  # the run log itself failed: the result still carries the reason
        pass
    try:
        coverage = float(config.get("coverage_level", 0.9))
        coverage = coverage if 0 < coverage < 1 else 0.9
    except Exception:
        coverage = 0.9
    return Tier1Result((), coverage, None, 0, 0.0, f"{reason.value}: {detail}", ids)
