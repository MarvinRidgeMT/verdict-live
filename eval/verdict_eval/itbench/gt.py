"""ITBench ground-truth loader: entity groups, aliases and root-cause units.

Format (``ground_truth.yaml`` in ``ArtificialAnalysis/ITBench-AA``): ``groups`` (id, kind,
namespace, ``filter`` regexes over names or an exact ``name``, ``root_cause``) and ``aliases``
(lists of group ids that name the same thing). Some files wrap these under ``spec:`` with
``kind: GroundTruth``.

A *root-cause unit* is one alias component holding at least one root-cause group. Matching any
group in the unit finds that root cause, and each unit counts once for recall, as in IBM's judge
prompt ("count each alias group only once"):
https://github.com/itbench-hub/ITBench-Evaluations/blob/14f026fc9cc348c4ecec5ab32714de954c95c1b1/itbench_evaluations/prompts/entity_correctness.py

NEVER import this module from code an agent can reach (snapshot index, offline tools, adapter)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Group:
    id: str
    kind: str
    namespace: str | None
    filters: tuple[str, ...]
    root_cause: bool
    # Some groups give an exact name instead of filters (11 of the 40 public root causes).
    name: str | None = None


@dataclass(frozen=True)
class GroundTruth:
    scenario: str
    groups: dict[str, Group]
    root_cause_units: tuple[frozenset[str], ...]


def _body(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError("ground truth is not a mapping")
    if doc.get("kind") == "GroundTruth" and isinstance(doc.get("spec"), dict):
        return doc["spec"]
    return doc


def _group(raw: dict[str, Any]) -> Group:
    filters = raw.get("filter") or []
    if isinstance(filters, str):
        filters = [filters]
    return Group(
        id=str(raw["id"]),
        kind=str(raw.get("kind", "")),
        namespace=raw.get("namespace"),
        filters=tuple(str(f) for f in filters),
        root_cause=bool(raw.get("root_cause", False)),
        name=str(raw["name"]) if raw.get("name") else None,
    )


def _components(ids: list[str], aliases: list[list[str]]) -> list[frozenset[str]]:
    parent = {i: i for i in ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for alias in aliases:
        for member in alias:
            if member not in parent:
                raise ValueError(f"alias names unknown group {member!r}")
        for member in alias[1:]:
            parent[find(member)] = find(alias[0])
    comps: dict[str, set[str]] = {}
    for i in ids:
        comps.setdefault(find(i), set()).add(i)
    return [frozenset(c) for c in comps.values()]


def load_ground_truth(path: Path, scenario: str) -> GroundTruth:
    body = _body(yaml.safe_load(Path(path).read_text()))
    raw_groups = body.get("groups")
    if not raw_groups:
        raise ValueError(f"{path}: no groups")
    groups = {g.id: g for g in (_group(r) for r in raw_groups)}
    aliases = [[str(m) for m in a] for a in (body.get("aliases") or [])]
    units = tuple(
        sorted(
            (c for c in _components(list(groups), aliases) if any(groups[i].root_cause for i in c)),
            key=lambda c: sorted(c),
        )
    )
    return GroundTruth(scenario=scenario, groups=groups, root_cause_units=units)


def load_all(gt_dir: Path) -> dict[str, GroundTruth]:
    """Every ``sre/Scenario-N/ground_truth.yaml`` under the downloaded ground-truth folder."""
    out = {}
    for path in sorted(Path(gt_dir).glob("sre/*/ground_truth.yaml")):
        scenario = path.parent.name
        out[scenario] = load_ground_truth(path, scenario)
    return out
