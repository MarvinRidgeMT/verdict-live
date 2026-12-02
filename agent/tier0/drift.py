"""Out-of-band drift on the fields a playbook watches.

A plain live-vs-Git compare is wrong: the API server fills in defaults (probe periods,
quantity formats). So drift here means both:
1. a manager other than `verdict-sync` owns the field (managedFields, operation Update, not a
   subresource), and
   https://kubernetes.io/docs/reference/using-api/server-side-apply/#field-management
2. every value Git specifies for that field differs from, or is missing in, the live object
   (live-only defaulted keys are ignored).
The owning entry's `time` dates the drift.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from agent.tier0.quantity import QuantityError, to_bytes

SYNC_MANAGER = "verdict-sync"
PROBES = ("livenessProbe", "readinessProbe", "startupProbe")
_FIELD_KEYS = {
    "resources": ("resources",),
    "env": ("env",),
    "image": ("image",),
    "probes": PROBES,
    "selector": ("selector",),
}


@dataclass(frozen=True)
class Drift:
    field: str
    manager: str
    time: str
    live: Any
    head: Any


def _container(obj: dict[str, Any], name: str | None) -> dict[str, Any]:
    for c in obj.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
        if c.get("name") == name:
            return c
    return {}


def _cpu(q: str) -> float:
    q = str(q)
    return float(q[:-1]) / 1000 if q.endswith("m") else float(q)


def _same_quantity(key: str, a: Any, b: Any) -> bool:
    try:
        if key == "cpu":
            return _cpu(a) == _cpu(b)
        return to_bytes(str(a)) == to_bytes(str(b))
    except (QuantityError, ValueError):
        return str(a) == str(b)


def _resources_equal(live: dict, head: dict) -> bool:
    for section in ("limits", "requests"):
        lv, hv = (live or {}).get(section) or {}, (head or {}).get(section) or {}
        if set(lv) != set(hv):
            return False
        if not all(_same_quantity(k, lv[k], hv[k]) for k in hv):
            return False
    return True


def _subset(head: Any, live: Any) -> bool:
    """Every value Git sets is present and equal live (live may carry server defaults)."""
    if isinstance(head, dict):
        return isinstance(live, dict) and all(
            k in live and _subset(v, live[k]) for k, v in head.items()
        )
    if isinstance(head, list):
        return (
            isinstance(live, list)
            and len(head) == len(live)
            and all(_subset(h, lv) for h, lv in zip(head, live, strict=True))
        )
    return head == live


def _differs(field: str, live: dict, head: dict) -> bool:
    if field == "resources":
        return not _resources_equal(live.get("resources", {}), head.get("resources", {}))
    if field == "env":

        def by_name(env):
            return {e.get("name"): e for e in env or []}

        lv, hv = by_name(live.get("env")), by_name(head.get("env"))
        return set(lv) != set(hv) or not all(_subset(hv[n], lv[n]) for n in hv)
    if field == "probes":
        for p in PROBES:
            if (p in head) != (p in live) or (p in head and not _subset(head[p], live[p])):
                return True
        return False
    if field == "image":
        return live.get("image") != head.get("image")
    if field == "selector":
        return live.get("selector") != head.get("selector")
    raise ValueError(f"unknown watched field {field!r}")


def _owned(fields_v1: dict, kind: str, container: str | None, field: str) -> bool:
    if kind == "Service":
        node = fields_v1.get("f:spec", {})
    else:
        key = "k:" + json.dumps({"name": container}, separators=(",", ":"))
        node = (
            fields_v1.get("f:spec", {})
            .get("f:template", {})
            .get("f:spec", {})
            .get("f:containers", {})
            .get(key, {})
        )
    return any(f"f:{k}" in node for k in _FIELD_KEYS[field])


def mismatched_field(
    live: dict[str, Any], head: dict[str, Any], container: str | None, watch: tuple[str, ...]
) -> str | None:
    """First watched field whose live value differs from Git (ignoring server defaults)."""
    if head.get("kind", "Deployment") == "Service":
        live_part, head_part = live.get("spec", {}), head.get("spec", {})
    else:
        live_part, head_part = _container(live, container), _container(head, container)
    return next((f for f in watch if _differs(f, live_part, head_part)), None)


def detect(
    live: dict[str, Any], head: dict[str, Any], container: str | None, watch: tuple[str, ...]
) -> Drift | None:
    """First watched field that drifted out of band, or None."""
    kind = head.get("kind", "Deployment")
    if kind == "Service":
        live_part, head_part = live.get("spec", {}), head.get("spec", {})
    else:
        live_part, head_part = _container(live, container), _container(head, container)
    for field in watch:
        if not _differs(field, live_part, head_part):
            continue
        for entry in (live.get("metadata") or {}).get("managedFields") or []:
            if (
                entry.get("manager") == SYNC_MANAGER
                or entry.get("operation") != "Update"
                or entry.get("subresource")
            ):
                continue
            if _owned(entry.get("fieldsV1") or {}, kind, container, field):
                return Drift(
                    field=field,
                    manager=str(entry.get("manager")),
                    time=str(entry.get("time", "")),
                    live={k: live_part.get(k) for k in _FIELD_KEYS[field]},
                    head={k: head_part.get(k) for k in _FIELD_KEYS[field]},
                )
    return None
