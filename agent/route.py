"""Which tier handles an incident: Tier 0 (playbook, zero frontier tokens) or Tier 1 (Claude).

Tier 0 only when, in order:
1. every firing alert is one we know (rules.yaml) and points at a boutique service;
2. exactly one (playbook rule, target) matches on status fields;
3. no other workload alerts, and every trace alert is on the target or one of its callers;
4. with SIE on: the SIE class for the target equals the rule's cause, Decide doesn't say
   escalate, and the class score (+ a small bonus on an incident-memory hit) reaches the
   calibrated threshold. With SIE off (the ablation) step 4 is skipped.
Every input is logged with an evidence id and the decision cites them all.

Learn from approval (opt-in, off in every eval; docs/demo/learn-from-approval.md): when the
rules above say Tier 1 and learning is on, an incident whose signature matches a past incident
with a fix a person approved and verify confirmed goes to Tier 0 to replay that fix, unless
Decide says escalate or the target shows no symptom here. The gate, approval, verify and revert
still run on the replayed fix. The route record says route_source learned_approval and names
the past incident (learned_from).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from agent.runlog import RunLogger
from agent.tier0 import facts as F
from agent.tier0.conditions import evaluate
from agent.tier0.memory import (
    IncidentMemory,
    JsonlMemory,
    LearnedMemory,
    alert_services,
    incident_signature,
    learn_enabled,
    signature,
    symptomatic,
)
from agent.tier0.playbook import Playbook, load_playbooks
from agent.types import RouteDecision

COMPONENT = "route"


def _unrecognized_alerts(incident: dict[str, Any]) -> list[str]:
    bad = []
    for a in incident.get("alerts", []):
        if a.get("status") != "firing":
            continue
        name = a.get("name")
        labels = a.get("labels", {})
        if name not in F.WORKLOAD_ALERTS | F.TRACE_ALERTS:
            bad.append(str(name))
        elif not labels.get("service") or labels.get("namespace", F.NAMESPACE) != F.NAMESPACE:
            bad.append(f"{name}(no boutique service)")
    return bad


def _matches(books: dict[str, Playbook], cands: list[F.Candidate]):
    found: dict[tuple[str, str, str], tuple[Playbook, F.Candidate]] = {}
    for cand in cands:
        for book in books.values():
            if book.target_kind == cand.target["kind"] and all(
                evaluate(m, cand.facts) for m in book.match
            ):
                found.setdefault((book.id, cand.target["kind"], cand.target["name"]), (book, cand))
    return list(found.values())


def _unexplained_services(incident: dict[str, Any], target_name: str) -> set[str]:
    workload, trace = F.alerting_services(incident)
    allowed = {target_name} | F.callers_of(target_name)
    return (workload - {target_name}) | (trace - allowed)


def _tier1(
    run_log,
    reasons,
    ids,
    *,
    rule=None,
    cause=None,
    target=None,
    sie=(None, None),
    threshold=None,
    memory_hit=None,
) -> RouteDecision:
    return _decide(
        run_log,
        "1",
        reasons,
        ids,
        rule=rule,
        cause=cause,
        target=target,
        sie=sie,
        threshold=threshold,
        memory_hit=memory_hit,
    )


def _decide(
    run_log: RunLogger,
    tier,
    reasons,
    ids,
    *,
    rule,
    cause,
    target,
    sie,
    threshold,
    memory_hit,
    learned_from=None,
) -> RouteDecision:
    record = {
        "tier": int(tier),
        "rule": rule,
        "cause_label": cause,
        "sie_class": sie[0],
        "sie_score": sie[1],
        "threshold": threshold,
        "memory_hit": memory_hit,
        "evidence_ids": list(ids),
        "reasons": list(reasons),
        "target": target,
    }
    if learned_from:
        record["route_source"] = "learned_approval"
        record["learned_from"] = learned_from
    summary = f"tier {tier}: {rule or 'no rule'}" + (f" ({', '.join(reasons)})" if reasons else "")
    line_id = run_log.log(
        component=COMPONENT,
        tier="0",  # route and Tier 0 lines are tier "0" (agreed with S0); the choice is in extra
        ok=True,
        result_summary=summary,
        args={"rule": rule, "target": target},
        extra=record,
    )
    # S0's RouteDecision: `rule` is always a string, `memory_hit` a bool (the past incident id
    # is in the run-log record above).
    return RouteDecision(
        tier=tier,
        rule=rule or "none",
        cause_label=cause,
        sie_class=sie[0],
        sie_score=sie[1],
        threshold=threshold,
        memory_hit=memory_hit is not None,
        evidence_ids=(*ids, line_id),
        reasons=tuple(reasons),
        target=target,
    )


def _learned_route(
    rules: RouteDecision,
    incident: dict[str, Any],
    evidence: dict[str, Any],
    sig: str,
    *,
    config: dict[str, Any],
    run_log: RunLogger,
    learned: LearnedMemory,
) -> RouteDecision | None:
    """Tier 0 replay of a learned approval, or None to keep the rules' Tier 1 decision."""
    fix = learned.lookup(sig)
    if fix is None:
        return None
    ids = list(rules.evidence_ids)
    target = dict(fix.target)
    common = {"rule": "learned_approval", "cause": fix.cause_label, "target": target}
    ids.append(
        run_log.log(
            component="route.memory",
            tier="0",
            ok=True,
            result_summary=f"learned approval from {fix.incident_id} for signature {sig}",
            args={"signature": sig},
            extra={
                "learned_from": fix.incident_id,
                "incident_signature": sig,
                "action": fix.action,
                "cause_label": fix.cause_label,
                "target": target,
            },
        )
    )
    shown = {c.target.get("name") for c in F.candidates(incident, evidence) if symptomatic(c.facts)}
    if target["name"] not in alert_services(incident) | shown:
        return _tier1(run_log, ["learned_target_not_alerting"], ids, memory_hit=fix.incident_id,
                      **common)  # fmt: skip
    threshold = float((config.get("routing") or {}).get("tier0_min_class_score", 0.5))
    decide = F.decide_score(evidence, target)
    if decide is not None:
        ids.append(decide[2])
        if decide[0] == "escalate" and decide[1] >= threshold:
            return _tier1(run_log, ["decide_escalate"], ids, threshold=threshold,
                          memory_hit=fix.incident_id, **common)  # fmt: skip
    d = _decide(
        run_log, "0", ["learned_approval"], ids, sie=(None, None), threshold=threshold,
        memory_hit=fix.incident_id, learned_from=fix.incident_id, **common,
    )  # fmt: skip
    return dataclasses.replace(d, learned=fix)


def route(
    incident: dict[str, Any],
    evidence: dict[str, Any],
    *,
    config: dict[str, Any],
    sie_on: bool,
    run_log: RunLogger,
    memory: IncidentMemory | None = None,
    learned: LearnedMemory | None = None,
    environ: Mapping[str, str] | None = None,
) -> RouteDecision:
    sig = incident_signature(incident, evidence)
    d = _route_rules(
        incident, evidence, config=config, sie_on=sie_on, run_log=run_log, memory=memory
    )
    if d.tier == "1" and "stale_evidence" not in d.reasons and learn_enabled(config, environ):
        tcfg = config.get("tier0") or {}
        store = learned or LearnedMemory(tcfg.get("learned_memory_path"))
        found = _learned_route(
            d, incident, evidence, sig, config=config, run_log=run_log, learned=store
        )
        if found is not None:
            d = found
    return dataclasses.replace(d, incident_signature=sig)


def _route_rules(
    incident: dict[str, Any],
    evidence: dict[str, Any],
    *,
    config: dict[str, Any],
    sie_on: bool,
    run_log: RunLogger,
    memory: IncidentMemory | None = None,
) -> RouteDecision:
    ids: list[str] = []
    if evidence.get("run_id") not in (None, run_log.run_id):
        # Evidence from another run must never drive an automatic fix (rules read it too).
        return _tier1(run_log, ["stale_evidence"], ids)
    unknown = _unrecognized_alerts(incident)
    if unknown:
        ids.append(
            run_log.log(
                component="route.alerts",
                tier="0",
                ok=True,
                result_summary=f"unrecognized alerts: {', '.join(unknown)[:250]}",
                extra={"unrecognized": unknown},
            )
        )
        return _tier1(run_log, ["unrecognized_alert"], ids)

    matches = _matches(load_playbooks(), F.candidates(incident, evidence))
    if not matches:
        return _tier1(run_log, ["no_rule"], ids)
    if len(matches) > 1:
        ids.append(
            run_log.log(
                component="route.rules",
                tier="0",
                ok=True,
                result_summary=f"{len(matches)} rules matched",
                extra={"matches": [[b.id, c.target["name"]] for b, c in matches]},
            )
        )
        return _tier1(run_log, ["multiple_candidates"], ids)

    book, cand = matches[0]
    target = dict(cand.target)
    ids.extend(cand.evidence_refs)
    ids.append(
        run_log.log(
            component="route.rules",
            tier="0",
            ok=True,
            result_summary=f"rule {book.id} matched {target['kind']}/{target['name']}",
            args=target,
            extra={"rule": book.id, "facts": {k: cand.facts[k] for k in sorted(cand.facts)}},
        )
    )
    common = {"rule": book.id, "cause": book.cause, "target": target}

    workload_alerting, _ = F.alerting_services(incident)
    if target["name"] not in workload_alerting:
        # Trace symptoms alone never pick a target: the fix must land where an alert points.
        return _tier1(run_log, ["target_not_alerting"], ids, **common)

    others = _unexplained_services(incident, target["name"])
    if others:
        ids.append(
            run_log.log(
                component="route.alerts",
                tier="0",
                ok=True,
                result_summary=f"other alerting services: {sorted(others)}",
                extra={"unexplained_services": sorted(others)},
            )
        )
        return _tier1(run_log, ["multiple_candidates"], ids, **common)

    hit = None
    memory_path = (config.get("tier0") or {}).get("memory_path")
    if memory is None and memory_path:
        memory = JsonlMemory(memory_path)  # the pipeline doesn't pass one; config names the store
    if memory is not None:
        hit = memory.lookup(signature(book.id, book.cause, target))
        if hit:
            ids.append(
                run_log.log(
                    component="route.memory",
                    tier="0",
                    ok=True,
                    result_summary=f"memory hit {hit.incident_id}",
                    extra={"memory_hit": hit.incident_id, "playbook": hit.playbook_id},
                )
            )
    memory_hit = hit.incident_id if hit else None

    if not sie_on:
        return _decide(
            run_log,
            "0",
            ["sie_off"],
            ids,
            sie=(None, None),
            threshold=None,
            memory_hit=memory_hit,
            **common,
        )

    routing = config["routing"]
    threshold = float(routing["tier0_min_class_score"])
    if routing.get("tier0_threshold_calibrated") is False:
        # Placeholder threshold: no 95%-precision evidence yet, so SIE-on Tier 0 stays off.
        return _tier1(
            run_log,
            ["threshold_uncalibrated"],
            ids,
            threshold=threshold,
            memory_hit=memory_hit,
            **common,
        )
    scored = F.class_score(evidence, target)
    if scored is None:
        return _tier1(
            run_log, ["sie_missing"], ids, threshold=threshold, memory_hit=memory_hit, **common
        )
    label, score, fact_id = scored
    ids.append(fact_id)
    sie = (label, score)
    if label != book.cause:
        return _tier1(
            run_log,
            ["sie_disagrees"],
            ids,
            sie=sie,
            threshold=threshold,
            memory_hit=memory_hit,
            **common,
        )
    decide = F.decide_score(evidence, target)
    if decide is not None:
        ids.append(decide[2])
        if decide[0] == "escalate" and decide[1] >= threshold:
            return _tier1(
                run_log,
                ["decide_escalate"],
                ids,
                sie=sie,
                threshold=threshold,
                memory_hit=memory_hit,
                **common,
            )
    bonus = float(config.get("tier0", {}).get("memory_bonus", 0.05)) if hit else 0.0
    if score + bonus < threshold:
        return _tier1(
            run_log,
            ["below_threshold"],
            ids,
            sie=sie,
            threshold=threshold,
            memory_hit=memory_hit,
            **common,
        )
    return _decide(
        run_log, "0", [], ids, sie=sie, threshold=threshold, memory_hit=memory_hit, **common
    )
