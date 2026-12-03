"""Alert grouping: which firing alerts belong to one incident.

Two alerts join a group when they start within WINDOW_S of each other AND their services sit
on one dependency path (evidence.graph.related). With SIE on, alerts whose services are not on
one path may still join when their texts are near-duplicates (bge-m3 cosine >= SIM); this is
how a storm of differently-labelled alerts about one failure collapses. Without SIE the rule
alone decides (VERDICT_SIE=off ablation).

    groups = group(alerts)                 # [[alert, ...], ...]
    gid = assign(alert, open_groups)       # hook for incident/ (VERDICT_GROUPING=sie)
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from evidence import graph, sie

WINDOW_S = 300.0
SIM = 0.86


def _ts(alert: dict[str, Any]) -> float:
    raw = alert.get("starts_at") or ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def service(alert: dict[str, Any]) -> str | None:
    labels = alert.get("labels") or {}
    if labels.get("service") or labels.get("deployment"):
        return labels.get("service") or labels.get("deployment")
    return graph.service_of_pod(labels.get("pod") or "") or labels.get("job")


def text(alert: dict[str, Any]) -> str:
    ann = alert.get("annotations") or {}
    return f"{alert.get('name')}: {ann.get('summary') or ''} {ann.get('description') or ''}".strip()


def _cos(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb) if na and nb else 0.0


def _embeddings(alerts: list[dict[str, Any]], use_sie: bool) -> list[list[float]] | None:
    if not use_sie:
        return None
    try:
        return [
            r.get("dense") or []
            for r in sie.encode("embed", [text(a) for a in alerts], output_types=["dense"])
        ]
    except sie.SieError as exc:
        sie.log_fallback("group", f"alert embeddings failed, dependency-path rule only: {exc}")
        return None


def related(
    a: dict[str, Any],
    b: dict[str, Any],
    ea: list[float] | None = None,
    eb: list[float] | None = None,
) -> bool:
    if abs(_ts(a) - _ts(b)) > WINDOW_S:
        return False
    sa, sb = service(a), service(b)
    if sa and sb and graph.related(sa, sb):
        return True
    return bool(ea and eb and _cos(ea, eb) >= SIM)


def group(alerts: list[dict[str, Any]], use_sie: bool | None = None) -> list[list[dict[str, Any]]]:
    """Union-find over the pairwise rule. Groups come back ordered by first start time."""
    alerts = sorted(alerts, key=_ts)
    use_sie = sie.available() if use_sie is None else use_sie
    emb = _embeddings(alerts, use_sie)
    parent = list(range(len(alerts)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(alerts)):
        for j in range(i + 1, len(alerts)):
            if _ts(alerts[j]) - _ts(alerts[i]) > WINDOW_S:
                break
            if related(alerts[i], alerts[j], emb[i] if emb else None, emb[j] if emb else None):
                parent[find(j)] = find(i)
    out: dict[int, list[dict[str, Any]]] = {}
    for i, a in enumerate(alerts):
        out.setdefault(find(i), []).append(a)
    return list(out.values())


def assign(
    alert: dict[str, Any], open_groups: dict[str, list[dict[str, Any]]], use_sie: bool | None = None
) -> str | None:
    """Group id in open_groups this alert belongs to, or None for a new incident."""
    use_sie = sie.available() if use_sie is None else use_sie
    for gid, members in open_groups.items():
        emb = _embeddings([alert, *members], use_sie)
        for k, m in enumerate(members, 1):
            if related(alert, m, emb[0] if emb else None, emb[k] if emb else None):
                return gid
    return None


def summary(alerts: list[dict[str, Any]], use_sie: bool) -> list[dict[str, Any]]:
    """For evidence.json extra.groups: one entry per group (names and services only)."""
    return [
        {
            "alerts": sorted({a.get("name", "?") for a in g}),
            "services": sorted({s for a in g if (s := service(a))}),
            "first_start": min((a.get("starts_at") or "" for a in g), default=""),
        }
        for g in group(alerts, use_sie)
    ]
