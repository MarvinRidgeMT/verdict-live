"""Is the cause's object drifted from Git, and in the cause's own fields? Decided in code.

Half the train faults are injected by drift: the live object differs from Git HEAD, or exists
only in the cluster. For those, a manifest patch is the wrong fix:
- Git is correct and live drifted in the cause's fields -> re-apply Git (action `resync`);
- the object is not in Git at all -> adopt it into Git, corrected (an adoption patch).

The comparison looks only at fields the Git manifest declares (server-added defaults such as
probe timings or port protocol are not drift). Named lists (env, containers) and exact maps
(selectors, ConfigMap data, labels) also count extra live entries. It stays within the fields a
fix may change (patch_scope), and pod-template annotations (rollout restarts) are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from agent.tier1.observe import Lookup
from agent.tier1.patch_scope import ALLOWED, CONTAINER, IMAGE

State = Literal["in_sync", "drifted", "not_in_git", "unknown"]
EXACT_MAPS = frozenset({"selector", "matchLabels", "data", "labels"})
IGNORED = frozenset({"annotations"})
_MISSING = object()

PROBES = tuple((*CONTAINER, p) for p in ("readinessProbe", "livenessProbe", "startupProbe"))
NETPOL = (("spec", "ingress"), ("spec", "egress"), ("spec", "podSelector"), ("spec", "policyTypes"))
CAUSE_FIELDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "memory_limit_too_low": ((*CONTAINER, "resources"),),
    "cpu_limit_too_low": ((*CONTAINER, "resources"),),
    "unschedulable_resources": ((*CONTAINER, "resources"),),
    "missing_env_var": ((*CONTAINER, "env"),),
    "wrong_env_value": ((*CONTAINER, "env"),),
    "injected_latency": ((*CONTAINER, "env"),),
    "probe_misconfigured": PROBES,
    "bad_image_tag": (IMAGE,),
    "rollout_strategy_blocks": (("spec", "strategy"), ("spec", "paused")),
    "networkpolicy_blocks_dependency": NETPOL,
    "service_selector_mismatch": (("spec", "selector"), ("spec", "template", "metadata", "labels")),
    "configmap_value_wrong": (("data",),),
}


@dataclass(frozen=True)
class Drift:
    state: State
    paths: tuple[str, ...] = ()  # dotted, for logs and prompts
    raw: tuple[tuple[str, ...], ...] = ()  # exact segments (keys may contain dots)


def _named(items: list[Any]) -> dict[str, Any] | None:
    if not all(isinstance(i, dict) and "name" in i for i in items):
        return None
    by = {str(i["name"]): i for i in items}
    return by if len(by) == len(items) else None


def _same_scalar(a: Any, b: Any) -> bool:
    return a == b or str(a) == str(b)


def declared_diff(git: Any, live: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Paths where `live` differs from what `git` declares (extra live entries count only in
    named lists and exact maps)."""
    if live is _MISSING:
        return [path]
    if isinstance(git, dict) and isinstance(live, dict):
        out: list[tuple[str, ...]] = []
        for k, v in git.items():
            if k not in IGNORED:
                out += declared_diff(v, live.get(k, _MISSING), (*path, str(k)))
        if path and path[-1] in EXACT_MAPS:
            out += [(*path, str(k)) for k in live if k not in git]
        return out
    if isinstance(git, list) and isinstance(live, list):
        gn, ln = _named(git), _named(live)
        if gn is not None and ln is not None:
            out = []
            for name, item in gn.items():
                out += declared_diff(item, ln.get(name, _MISSING), (*path, f"[name={name}]"))
            return out + [(*path, f"[name={n}]") for n in ln if n not in gn]
        if len(git) != len(live):
            return [path]
        out = []
        for i, (g, lv) in enumerate(zip(git, live, strict=True)):
            out += declared_diff(g, lv, (*path, f"[{i}]"))
        return out
    return [] if _same_scalar(git, live) else [path]


def _under(path: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    if len(path) < len(prefix):
        return False
    return all(
        p == q or (p == "*" and q.startswith("[name=")) for p, q in zip(prefix, path, strict=False)
    )


def compare(git_doc: dict[str, Any] | None, live: Lookup, kind: str) -> Drift:
    if live.status != "ok" or live.obj is None:
        return Drift("unknown")
    if git_doc is None:
        return Drift("not_in_git")
    scope = tuple(
        p
        for p in (*ALLOWED.get(kind, ()), *((IMAGE,) if kind == "Deployment" else ()))
        if p[-1] not in IGNORED
    )
    paths = [p for p in declared_diff(git_doc, live.obj) if any(_under(p, s) for s in scope)]
    if not paths:
        return Drift("in_sync")
    raw = tuple(sorted(set(paths)))
    return Drift("drifted", tuple(".".join(p) for p in raw), raw)


def touches_cause(drift: Drift, cause_label: str) -> bool:
    """Did the drift hit the fields this cause is about (so re-applying Git fixes it)?"""
    if drift.state != "drifted":
        return False
    prefixes = CAUSE_FIELDS.get(cause_label, ())
    return any(_under(p, prefix) for p in drift.raw for prefix in prefixes)
