"""Tier 1: Claude investigates hard cases and returns a cause SET. STUB (S0).

The stub makes exactly one structured `claude -p` call (no tools) over the incident and
evidence facts and turns the answer into a Tier1Result. S2 replaces it with the bounded
investigation loop (verdict-read MCP), the Skeptic, fix drafting and conformal calibration.
Code never trusts the model's citations: evidence ids it names must exist in evidence.json,
otherwise the cause cites the run-log line of the model call itself.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agent.llm import LlmClient
from agent.runlog import RunLogger
from agent.types import Cause, Proposal, RouteDecision, Tier1Result

OBJECT_REF = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "name", "namespace"],
    "properties": {
        "kind": {"type": "string", "enum": ["Deployment", "ConfigMap", "Service", "NetworkPolicy"]},
        "name": {"type": "string"},
        "namespace": {"type": "string"},
    },
}
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["cause_set", "proposal", "no_action"],
    "properties": {
        "cause_set": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["cause_label", "target", "score", "evidence_ids"],
                "properties": {
                    "cause_label": {"type": "string", "pattern": "^[a-z][a-z0-9_.-]*$"},
                    "target": {"anyOf": [OBJECT_REF, {"type": "null"}]},
                    "score": {"type": "number", "minimum": 0, "maximum": 1},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "proposal": {
            "anyOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["diff", "rationale", "cause_label", "target", "verify_contract"],
                    "properties": {
                        "diff": {"type": "string"},
                        "rationale": {"type": "string"},
                        "cause_label": {"type": "string"},
                        "target": OBJECT_REF,
                        "verify_contract": {"type": ["string", "null"]},
                    },
                },
                {"type": "null"},
            ]
        },
        "no_action": {"type": "boolean"},
    },
}
SYSTEM = (
    "You are the Tier 1 investigator of an on-call agent for a Kubernetes cluster running "
    "Online Boutique. Given an incident and extracted evidence facts, return every plausible "
    "root cause as a set (cause_label, target, score in [0,1], cited evidence ids), highest "
    "score first, and optionally one minimal fix as a unified diff against "
    "platform/manifests/. Set no_action=true only if nothing should change. Cite only "
    "evidence ids that appear in the facts."
)


def _prompt(incident: Mapping[str, Any], evidence: Mapping[str, Any]) -> str:
    facts = [
        {k: f.get(k) for k in ("evidence_id", "kind", "subject", "text", "score")}
        for f in evidence.get("facts") or []
    ]
    summary = {
        "incident_id": incident["incident_id"],
        "alerts": [
            {k: a.get(k) for k in ("name", "severity", "status", "labels", "annotations")}
            for a in incident.get("alerts") or []
        ],
        "pods": [
            {"namespace": p["namespace"], "name": p["name"], "phase": p["phase"]}
            for p in incident.get("pods") or []
        ],
    }
    return (
        "INCIDENT\n" + json.dumps(summary, indent=1) + "\n\nFACTS\n" + json.dumps(facts, indent=1)
    )


def _finite(causes: Any) -> list[dict[str, Any]]:
    """Causes with a finite score in [0, 1] (NaN passes JSON Schema but isn't JSON)."""
    out = []
    for c in causes or []:
        try:
            score = float(c["score"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(score) and 0.0 <= score <= 1.0:
            out.append(c)
    return out


def _cited(ids: Sequence[str], known: set[str], fallback: tuple[str, ...]) -> tuple[str, ...]:
    kept = tuple(i for i in ids if i in known)
    return kept or fallback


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
) -> Tier1Result:
    coverage = float(config["coverage_level"])
    res = llm.run_claude(
        _prompt(incident, evidence),
        SYSTEM,
        max_turns=int(config["max_turns"]["tier1_investigate"]),
        json_schema=OUTPUT_SCHEMA,
        component="tier1.investigate",
        run_log=run_log,
        tier="1",
        timeout_s=timeout_s,
        budget_usd=budget_usd,
    )
    tokens, cost = res.frontier_tokens, res.cost_usd_list_equiv
    if not res.ok or not isinstance(res.json, dict):
        reason = res.error or "Tier 1 returned no structured answer"
        return Tier1Result((), coverage, None, tokens, cost, reason, res.evidence_ids)
    known = {f["evidence_id"] for f in evidence.get("facts") or []}
    fallback = res.evidence_ids[:1]
    causes = tuple(
        Cause(
            cause_label=c["cause_label"],
            target=c.get("target"),
            score=float(c["score"]),
            evidence_ids=_cited(c.get("evidence_ids") or [], known, fallback),
        )
        for c in sorted(_finite(res.json.get("cause_set")), key=lambda c: -float(c["score"]))
    )
    raw = res.json.get("proposal")
    proposal = None
    if isinstance(raw, dict) and raw.get("diff"):
        proposal = Proposal(
            diff=raw["diff"],
            rationale=raw.get("rationale", ""),
            evidence_ids=causes[0].evidence_ids if causes else fallback,
            cause_label=raw["cause_label"],
            target=raw["target"],
            verify_contract=raw.get("verify_contract"),
        )
    no_action = bool(res.json.get("no_action")) and proposal is None
    reason = None if (proposal or no_action) else "Tier 1 found no fix it is confident in"
    return Tier1Result(
        causes, coverage, proposal, tokens, cost, reason, res.evidence_ids, no_action=no_action
    )
