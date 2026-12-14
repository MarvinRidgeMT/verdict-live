"""Exact cause-set search: score every set of 1-3 candidate causes in code (spec Part B).

score(S) = w1*explained(S) + w2*supported(S) - w3*contradicted(S)
           + w4*obs_true(S) - w5*obs_false(S) - w6*(|S| - 1)

- explained: fraction of alerting services covered; a cause covers a service if it sits on that
  service or on a service it calls, transitively (DepGraph).
- supported / contradicted: distinct *relevant* evidence ids for / against, over all facts. A fact
  is relevant to a cause if it names no service, or its service is the cause's service or calls
  it (review rule R6).
- obs_true / obs_false: fraction of *decided* predicted observations confirmed / refuted.
  `unknown` counts as neither; a rate/latency check on a service that is already alerting just
  restates the alert and is treated as unknown (R4), and so is a check whose kind can't tell this
  cause from "not this cause" (`NON_DISCRIMINATING`, R10 applied to the investigator's own
  predictions).
- A set of size > 1 is eligible only if every member covers an alerting service no other member
  covers (R5). Every set is enumerated and scored; ineligible sets are counted, not ranked.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Literal

from agent.tier1.conformal import CauseKey, ConformalOut
from agent.tier1.depgraph import DepGraph, SelectorLookup
from agent.tier1.evidence_facts import EvidenceFact
from agent.tier1.model import ErrorRateAbove, Hypothesis, LatencyP95Above, Observation
from agent.tier1.observe import CheckResult
from agent.tier1.settings import Tier1Settings, Weights
from agent.tier1.taxonomy import labels as taxonomy_labels
from agent.tier1.taxonomy import load_taxonomy

DEFAULT_LABELS = taxonomy_labels(load_taxonomy())
MAX_SET_SIZE = 3
NO_CAUSE = "unknown"
NOISE = "benign_noise"
Decision = Literal["proceed", "ask_human", "no_action"]
# Predicted-observation kinds whose outcome is the same whether or not the cause is real, so code
# must not count them for or against it (R10, as the Skeptic's REFUTERS already does).
# A Service selector change removes the Service's endpoints but touches no pod: callers' gRPC
# connections to the old pod IPs stay established (kube-proxy/conntrack keep existing flows), so
# calls keep flowing until a pod or the connection restarts, and nothing restarts. Live train run,
# 2026-12-13: 0 endpoints, yet frontend -> productcatalogservice still at 10.5 and 1.6 calls/s;
# `no_traffic` false twice made the right lone cause "refuted by its own checks".
# NetworkPolicy blocks are unchanged: that fault family rolls the guarded pods, so callers
# reconnect and `no_traffic` does discriminate (faults/families/netpol_cascade.py).
NON_DISCRIMINATING: dict[str, frozenset[str]] = {
    "service_selector_mismatch": frozenset({"no_traffic", "restarts_rising"}),
}


@dataclass(frozen=True)
class DecideScore:
    cause_label: str
    target: str | None
    score: float


@dataclass(frozen=True)
class Candidate:
    cause_label: str
    target: str
    service: str | None
    supporting: frozenset[str]
    contradicting: frozenset[str]
    checks: tuple[CheckResult, ...] = ()
    observations: tuple[Observation, ...] = ()
    decide_score: float | None = None
    source: Literal["hypothesis", "decide"] = "hypothesis"

    @property
    def key(self) -> CauseKey:
        return (self.cause_label, self.target)

    def count(self, verdict: str) -> int:
        return sum(1 for c in self.checks if c.verdict == verdict)


@dataclass(frozen=True)
class SetScore:
    total: float
    explained: float
    supported: float
    contradicted: float
    obs_true: float
    obs_false: float
    size: int


@dataclass(frozen=True)
class ScoredSet:
    members: tuple[Candidate, ...]
    score: SetScore
    final: float


@dataclass(frozen=True)
class SearchResult:
    ranked: tuple[ScoredSet, ...]
    n_enumerated: int
    n_ineligible: int


@dataclass(frozen=True)
class ScoredCause:
    cause_label: str
    target: str
    service: str | None
    probability: float


@dataclass(frozen=True)
class CauseSetResult:
    decision: Decision
    causes: tuple[ScoredCause, ...]
    coverage_level: float
    stub: bool
    calibrated: bool
    best_set: tuple[CauseKey, ...]
    evidence_ids: tuple[str, ...]
    reason: str = ""
    extra: dict = field(default_factory=dict)


def restates_alert(obs: Observation, alerting: frozenset[str]) -> bool:
    return isinstance(obs, ErrorRateAbove | LatencyP95Above) and obs.service in alerting


def _neutral(label: str, obs: Observation, alerting: frozenset[str]) -> str:
    """Why a predicted observation counts as unknown for `label`, or "" if it counts."""
    if restates_alert(obs, alerting):
        return "restates a firing alert"
    if obs.kind in NON_DISCRIMINATING.get(label, frozenset()):
        return f"{obs.kind} does not discriminate {label}"
    return ""


def _relevant(fact: EvidenceFact, service: str | None, graph: DepGraph) -> bool:
    if fact.service is None:
        return True
    return service is not None and (fact.service == service or service in graph.deps(fact.service))


def _ids(cited, by_id, service, graph, notes, label) -> frozenset[str]:
    unknown = sorted(set(cited) - set(by_id))
    if unknown:
        notes.append(f"{label}: ignored unknown evidence ids {unknown}")
    return frozenset(i for i in cited if i in by_id and _relevant(by_id[i], service, graph))


def _from_hypothesis(h, results, by_id, graph, alerting, selector, notes) -> Candidate:
    service = graph.service_of(h.target_resource, selector)
    checks = tuple(
        CheckResult("unknown", why, r.query) if (why := _neutral(h.cause_label, o, alerting)) else r
        for o, r in zip(h.predicted_observations, results, strict=True)
    )
    label = f"{h.cause_label}@{h.target_resource}"
    return Candidate(
        cause_label=h.cause_label,
        target=h.target_resource,
        service=service,
        supporting=_ids(h.supporting_evidence_ids, by_id, service, graph, notes, label),
        contradicting=_ids(h.contradicting_evidence_ids, by_id, service, graph, notes, label),
        checks=checks,
        observations=tuple(h.predicted_observations),
    )


def _merge(a: Candidate, b: Candidate) -> Candidate:
    return Candidate(
        cause_label=a.cause_label,
        target=a.target,
        service=a.service,
        supporting=a.supporting | b.supporting,
        contradicting=a.contradicting | b.contradicting,
        checks=a.checks + b.checks,
        observations=a.observations + b.observations,
    )


def _dropped(c: Candidate) -> bool:
    """Spec: contradicted hypotheses are dropped (net negative on evidence and predictions)."""
    return len(c.contradicting) > len(c.supporting) and c.count("false") > c.count("true")


def _decide_for(c: Candidate, decide: list[DecideScore]) -> float | None:
    exact = [d.score for d in decide if d.cause_label == c.cause_label and d.target == c.target]
    loose = [d.score for d in decide if d.cause_label == c.cause_label and d.target is None]
    return max(exact or loose) if (exact or loose) else None


def build_candidates(
    hypotheses: list[Hypothesis],
    checks: list[list[CheckResult]],
    decide: list[DecideScore],
    facts: list[EvidenceFact],
    graph: DepGraph,
    alerting: frozenset[str],
    settings: Tier1Settings,
    selector: SelectorLookup | None = None,
    known_labels: frozenset[str] | None = None,
) -> tuple[list[Candidate], list[str]]:
    """Merge hypotheses into candidates, add top-k Decide singles, drop and cap (<= 15)."""
    notes: list[str] = []
    by_id = {f.evidence_id: f for f in facts}
    merged: dict[CauseKey, Candidate] = {}
    for h, results in zip(hypotheses, checks, strict=True):
        if h.cause_label == NO_CAUSE:
            notes.append(f"skipped label 'unknown' on {h.target_resource}")
            continue
        c = _from_hypothesis(h, results, by_id, graph, alerting, selector, notes)
        merged[c.key] = _merge(merged[c.key], c) if c.key in merged else c
    out: list[Candidate] = []
    for c in merged.values():
        if _dropped(c):
            notes.append(f"dropped contradicted {c.cause_label}@{c.target}")
            continue
        out.append(_with_decide(c, decide))
    known = known_labels if known_labels is not None else DEFAULT_LABELS
    foreign = sorted({d.cause_label for d in decide if d.cause_label not in known})
    if foreign:
        notes.append(f"ignored Decide labels outside the taxonomy: {foreign}")
    singles = sorted(
        (
            d
            for d in decide
            if d.target
            and d.cause_label in known
            and d.cause_label != NO_CAUSE
            and (d.cause_label, d.target) not in merged
        ),
        key=lambda d: (-d.score, d.cause_label, d.target),
    )[: settings.top_k_decide]
    for d in singles:
        out.append(
            Candidate(
                d.cause_label,
                d.target,
                graph.service_of(d.target, selector),
                frozenset(),
                frozenset(),
                decide_score=d.score,
                source="decide",
            )
        )
    if len(out) > settings.max_candidates:
        notes.append(f"capped {len(out)} candidates at {settings.max_candidates}")
    return out[: settings.max_candidates], notes


def _with_decide(c: Candidate, decide: list[DecideScore]) -> Candidate:
    score = _decide_for(c, decide)
    if score is None:
        return c
    return Candidate(
        c.cause_label,
        c.target,
        c.service,
        c.supporting,
        c.contradicting,
        c.checks,
        c.observations,
        score,
        c.source,
    )


def covers(c: Candidate, alert: str, graph: DepGraph) -> bool:
    return c.service is not None and (c.service == alert or c.service in graph.deps(alert))


def _independently_confirmed(c: Candidate) -> bool:
    """Own evidence plus a prediction that code confirmed (alert restatements don't count)."""
    return bool(c.supporting) and c.count("true") > 0


def eligible(members: tuple[Candidate, ...], alerting: frozenset[str], graph: DepGraph) -> bool:
    """A multi-cause set is eligible only if every member earns its place: it covers an
    alerting service no other member covers, or it is independently confirmed (R5; review of
    2026-12-01: two real faults upstream of the same alerts must still be able to pair)."""
    if len(members) == 1:
        return True
    for c in members:
        others = [o for o in members if o is not c]
        unique = any(
            covers(c, a, graph) and not any(covers(o, a, graph) for o in others) for a in alerting
        )
        if not unique and not _independently_confirmed(c):
            return False
    return True


def score_set(
    members: tuple[Candidate, ...],
    alerting: frozenset[str],
    n_evidence: int,
    graph: DepGraph,
    w: Weights,
) -> SetScore:
    covered = {a for a in alerting if any(covers(c, a, graph) for c in members)}
    explained = len(covered) / len(alerting) if alerting else 0.0
    sup = set().union(*(c.supporting for c in members))
    con = set().union(*(c.contradicting for c in members))
    supported = len(sup) / n_evidence if n_evidence else 0.0
    contradicted = len(con) / n_evidence if n_evidence else 0.0
    n_true = sum(c.count("true") for c in members)
    n_false = sum(c.count("false") for c in members)
    decided = n_true + n_false
    obs_true = n_true / decided if decided else 0.0
    obs_false = n_false / decided if decided else 0.0
    size = len(members)
    total = (
        w.w1 * explained
        + w.w2 * supported
        - w.w3 * contradicted
        + w.w4 * obs_true
        - w.w5 * obs_false
        - w.w6 * (size - 1)
    )
    return SetScore(total, explained, supported, contradicted, obs_true, obs_false, size)


def search(
    candidates: list[Candidate],
    alerting: frozenset[str],
    n_evidence: int,
    graph: DepGraph,
    settings: Tier1Settings,
) -> SearchResult:
    ranked: list[ScoredSet] = []
    n_enumerated = n_ineligible = 0
    for size in range(1, MAX_SET_SIZE + 1):
        for members in itertools.combinations(candidates, size):
            n_enumerated += 1
            s = score_set(members, alerting, n_evidence, graph, settings.weights)
            if not eligible(members, alerting, graph):
                n_ineligible += 1
                continue
            decide = [c.decide_score or 0.0 for c in members]
            final = s.total + settings.decide_weight * sum(decide) / len(decide)
            ranked.append(ScoredSet(members, s, final))
    ranked.sort(key=lambda r: (-r.final, len(r.members), sorted(c.key for c in r.members)))
    return SearchResult(tuple(ranked), n_enumerated, n_ineligible)


def inclusion_probs(ranked: tuple[ScoredSet, ...], temperature: float) -> dict[CauseKey, float]:
    """Softmax over set scores; a cause's probability is the mass of the sets containing it."""
    if not ranked:
        return {}
    top = ranked[0].final
    weights = [math.exp((r.final - top) / temperature) for r in ranked]
    total = sum(weights)
    probs: dict[CauseKey, float] = {}
    for r, wt in zip(ranked, weights, strict=True):
        for c in r.members:
            probs[c.key] = probs.get(c.key, 0.0) + wt / total
    return probs


def _below_floor(c: Candidate) -> str:
    """Absolute plausibility (softmax is only relative): a lone cause that code refuted, or
    that has neither cited evidence nor a confirmed prediction, never proceeds."""
    if c.count("false") > c.count("true"):
        return "single cause is refuted by its own checks"
    if not c.supporting and c.count("true") == 0:
        return "single cause has no evidence and no confirmed check"
    return ""


def _unknown(conf: ConformalOut, best: tuple[CauseKey, ...], reason: str) -> CauseSetResult:
    return CauseSetResult(
        decision="ask_human",
        causes=(ScoredCause(NO_CAUSE, "", None, 0.0),),
        coverage_level=conf.coverage_level,
        stub=conf.stub,
        calibrated=conf.calibrated,
        best_set=best,
        evidence_ids=(),
        reason=reason,
    )


def decide(
    result: SearchResult, probs: dict[CauseKey, float], conf: ConformalOut
) -> CauseSetResult:
    """The conformal set alone decides (R7): 1 -> proceed (no_action for benign noise),
    2+ -> ask_human with the set, none plausible -> ask_human with `unknown`."""
    if not result.ranked or result.ranked[0].score.explained == 0.0:
        return _unknown(conf, (), "no candidate explains any alerting service")
    best = result.ranked[0]
    best_keys = tuple(c.key for c in best.members)
    if not conf.members:
        return _unknown(conf, best_keys, "conformal set is empty")
    by_key = {c.key: c for r in result.ranked for c in r.members}
    causes = tuple(
        ScoredCause(k[0], k[1], by_key[k].service, round(probs.get(k, 0.0), 6))
        for k in conf.members
    )
    evidence = sorted(set().union(*(by_key[k].supporting for k in conf.members)))
    if len(causes) == 1:
        only = by_key[conf.members[0]]
        floor = _below_floor(only)
        if floor:
            return CauseSetResult(
                decision="ask_human",
                causes=causes,
                coverage_level=conf.coverage_level,
                stub=conf.stub,
                calibrated=conf.calibrated,
                best_set=best_keys,
                evidence_ids=tuple(evidence),
                reason=floor,
            )
        decision: Decision = "no_action" if causes[0].cause_label == NOISE else "proceed"
    else:
        decision = "ask_human"
    return CauseSetResult(
        decision=decision,
        causes=causes,
        coverage_level=conf.coverage_level,
        stub=conf.stub,
        calibrated=conf.calibrated,
        best_set=best_keys,
        evidence_ids=tuple(evidence),
        reason=f"conformal set of {len(causes)}",
    )
