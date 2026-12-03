"""Average precision at full recall, the ITBench-AA SRE headline metric.

Per repeat: if every ground-truth root cause is found, the score is the precision of the
submitted contributing-factor entities, TP / (TP + FP); otherwise it is 0. The headline is
the average over tasks x repeats. Sources:
- https://huggingface.co/blog/ibm-research/itbench-aa ("Scoring uses average precision at
  full recall ...")
- https://artificialanalysis.ai/evaluations/itbench-aa (3 repeats, 100-turn cap)

Matching is deterministic: kind (case-insensitive), namespace (not for cluster-scoped kinds),
and either the group's exact ``name`` or a full regex match against its ``filter``. Artificial
Analysis uses LLM-normalized entity matching
(https://artificialanalysis.ai/methodology/intelligence-benchmarking), so our numbers can differ
from theirs on how loosely a name is matched. ``lenient=True`` is a sensitivity check only:
workload kinds are interchangeable, the filter needs to match a prefix, and a workload named N
matches a pod filter ``N-.*``."""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass
from functools import lru_cache
from statistics import fmean
from typing import Any

from verdict_eval.itbench.gt import GroundTruth, Group

CLUSTER_SCOPED_KINDS = frozenset({"namespace", "node"})
log = logging.getLogger(__name__)
WORKLOAD_KINDS = frozenset(
    {"pod", "deployment", "replicaset", "statefulset", "daemonset", "service"}
)


@dataclass(frozen=True)
class Entity:
    namespace: str
    kind: str
    name: str


@dataclass(frozen=True)
class RepeatScore:
    scenario: str
    repeat: int
    precision: float
    recall: float
    score: float
    tp: int
    fp: int
    matched_units: int
    unmatched: tuple[str, ...]


def parse_entity(text: Any) -> Entity | None:
    """``namespace/Kind/name`` (IBM's naming rule) or None."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split("/")
    if len(parts) != 3 or not all(p.strip() for p in parts):
        return None
    ns, kind, name = (p.strip() for p in parts)
    return Entity(ns, kind, name)


def predicted_entities(agent_output: Any) -> list[str]:
    """Names of entities with ``contributing_factor: true``, de-duplicated, order kept."""
    entities = agent_output.get("entities") if isinstance(agent_output, dict) else None
    if not isinstance(entities, list):
        return []
    seen: dict[Any, str] = {}
    for item in entities:
        if isinstance(item, dict) and item.get("contributing_factor") is True:
            name = item.get("name")
            text = name.strip() if isinstance(name, str) else repr(name)
            entity = parse_entity(text)
            # Kind matching is case-insensitive, so ".../Pod/x" and ".../pod/x" are one entity.
            key = (entity.namespace, entity.kind.lower(), entity.name) if entity else text
            seen.setdefault(key, text)
    return list(seen.values())


def _matches(entity: Entity, group: Group, lenient: bool) -> bool:
    kind, gkind = entity.kind.lower(), group.kind.lower()
    if kind != gkind and not (lenient and kind in WORKLOAD_KINDS and gkind in WORKLOAD_KINDS):
        return False
    if (
        group.namespace
        and gkind not in CLUSTER_SCOPED_KINDS
        and entity.namespace != group.namespace
    ):
        return False
    if group.name is not None and entity.name == group.name:
        return True
    patterns = [p for p in (_compile(f) for f in group.filters) if p is not None]
    if not lenient:
        return any(p.fullmatch(entity.name) for p in patterns)
    # A workload named N owns pods named N-<hash>, so N also matches a pod filter "N-.*".
    names = (entity.name, entity.name + "-")
    return any(p.match(n) for p in patterns for n in names)


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str] | None:
    """A group filter as a regex. One public filter is ``*.*`` (not a valid regex); a leading
    ``*`` is read as the wildcard it was meant to be (``.*``). Anything else invalid matches
    nothing rather than crashing the scorer."""
    for candidate in (pattern, ".*" + pattern[1:] if pattern.startswith("*") else None):
        if candidate is None:
            continue
        try:
            return re.compile(candidate)
        except re.error:
            continue
    log.warning("ground-truth filter %r is not a usable regex; it matches nothing", pattern)
    return None


def score_repeat(
    gt: GroundTruth, agent_output: Any, repeat: int, lenient: bool = False
) -> RepeatScore:
    names = predicted_entities(agent_output)
    hit_units: set[int] = set()
    tp = 0
    unmatched = []
    for name in names:
        entity = parse_entity(name)
        hits = set()
        if entity is not None:
            hits = {
                i
                for i, unit in enumerate(gt.root_cause_units)
                if any(_matches(entity, gt.groups[g], lenient) for g in unit)
            }
        if hits:
            tp += 1
            hit_units |= hits
        else:
            unmatched.append(name)
    fp = len(names) - tp
    precision = tp / len(names) if names else 0.0
    n_units = len(gt.root_cause_units)
    recall = len(hit_units) / n_units if n_units else 0.0
    return RepeatScore(
        scenario=gt.scenario,
        repeat=repeat,
        precision=precision,
        recall=recall,
        score=precision if n_units and len(hit_units) == n_units else 0.0,
        tp=tp,
        fp=fp,
        matched_units=len(hit_units),
        unmatched=tuple(unmatched),
    )


def aggregate(scores: list[RepeatScore], n_boot: int = 10_000, seed: int = 0) -> dict[str, Any]:
    """Mean of per-task means, with a 95% percentile bootstrap that resamples tasks (each task
    keeps all its repeats). With equal repeats per task this equals the mean over
    tasks x repeats that Artificial Analysis reports."""
    if not scores:
        raise ValueError("no scores to aggregate")
    if n_boot < 1:
        raise ValueError("n_boot must be at least 1")
    by_task: dict[str, list[float]] = {}
    for s in scores:
        by_task.setdefault(s.scenario, []).append(s.score)
    task_means = {t: fmean(v) for t, v in sorted(by_task.items())}
    means = list(task_means.values())
    rng = random.Random(seed)
    boots = sorted(fmean(rng.choices(means, k=len(means))) for _ in range(n_boot))
    lo = boots[int(0.025 * (n_boot - 1))]
    hi = boots[int(0.975 * (n_boot - 1))]
    return {
        "mean": fmean(means),
        "ci95": (lo, hi),
        "n_tasks": len(means),
        "n_repeats": len(scores),
        "per_task": {t: {"mean": m, "scores": by_task[t]} for t, m in task_means.items()},
    }
