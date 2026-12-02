"""Field-level rules for what a fix may change, checked before anything is committed.

The same rules are enforced at admission for the agent accounts
(platform/manifests/rbac/agent-guardrails.yaml); keep the two in step. Each rule closes a
way a fix could pass verify while weakening the cluster, or leave something undo cannot
put back:

- Only `spec`, `data`, `binaryData`, labels and annotations may change. `immutable: true`
  on a ConfigMap can never be undone; finalizers and owner references change lifecycle.
- NetworkPolicy: `podSelector`, `policyTypes` and `egress` are frozen, and every ingress
  rule must name its callers (non-empty pod selectors, no namespace or IP blocks) and its
  ports: every caller by `matchLabels` (no expressions, which can match almost every pod;
  no namespace or IP blocks) and every port by number. `ingress: [{}]` would "fix" every
  cascade by allowing everything.
- Service: only `selector` and each port's `targetPort` may change, and never on an
  external (NodePort / LoadBalancer) Service.
"""

from __future__ import annotations

from typing import Any

EDITABLE_TOP = frozenset({"apiVersion", "kind", "metadata", "spec", "data", "binaryData"})
EDITABLE_META = frozenset({"labels", "annotations"})
EXTERNAL_SERVICE_TYPES = frozenset({"NodePort", "LoadBalancer"})

Obj = dict[str, Any]


def object_refusals(before: Obj, after: Obj) -> list[str]:
    """Why changing `before` into `after` is not an allowed fix ([] if it is)."""
    name = f"{before.get('kind')} {before.get('metadata', {}).get('name')}"
    out = [f"{name}: {r}" for r in _generic(before, after)]
    kind = before.get("kind")
    if kind == "NetworkPolicy":
        out += [f"{name}: {r}" for r in _netpol(before.get("spec") or {}, after.get("spec") or {})]
    elif kind == "Service":
        out += [f"{name}: {r}" for r in _service(before.get("spec") or {}, after.get("spec") or {})]
    return out


def _changed_keys(a: Obj, b: Obj) -> list[str]:
    return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))


def _generic(before: Obj, after: Obj) -> list[str]:
    out = [
        f"fixes may not change `{k}`" for k in _changed_keys(before, after) if k not in EDITABLE_TOP
    ]
    meta_b, meta_a = before.get("metadata") or {}, after.get("metadata") or {}
    out += [
        f"fixes may not change metadata.{k}"
        for k in _changed_keys(meta_b, meta_a)
        if k not in EDITABLE_META
    ]
    return out


def _netpol(before: Obj, after: Obj) -> list[str]:
    out = [
        f"fixes may not change spec.{field}"
        for field in ("podSelector", "policyTypes", "egress")
        if before.get(field) != after.get(field)
    ]
    for i, rule in enumerate(after.get("ingress") or []):
        out += [f"ingress[{i}]: {r}" for r in _rule_refusals(rule)]
    return out


def _rule_refusals(rule: Obj) -> list[str]:
    out = []
    peers = rule.get("from") or []
    if not peers:
        out.append("must name its callers in `from` (an empty `from` allows every caller)")
    if not rule.get("ports"):
        out.append("must list its ports (no `ports` allows every port)")
    for k, port in enumerate(rule.get("ports") or []):
        number = port.get("port")
        if not isinstance(number, int) or isinstance(number, bool) or "endPort" in port:
            out.append(f"ports[{k}]: must name one port by number (no `port` allows every port)")
    for j, peer in enumerate(peers):
        if "namespaceSelector" in peer or "ipBlock" in peer:
            out.append(f"from[{j}]: only pod selectors in this namespace are allowed")
        selector = peer.get("podSelector") or {}
        if "matchExpressions" in selector or not selector.get("matchLabels"):
            # NotIn / DoesNotExist expressions can match almost every pod.
            out.append(f"from[{j}]: callers must be named by matchLabels")
    return out


def _port_identity(port: Obj) -> tuple[Any, ...]:
    return (
        port.get("name"),
        port.get("port"),
        port.get("protocol", "TCP"),
        port.get("nodePort"),
        port.get("appProtocol"),
    )


def _service(before: Obj, after: Obj) -> list[str]:
    if before.get("type") in EXTERNAL_SERVICE_TYPES:
        return [f"fixes may not change an external ({before.get('type')}) Service"]
    out = [
        f"fixes may not change spec.{k}"
        for k in _changed_keys(before, after)
        if k not in {"selector", "ports"}
    ]
    ports_b, ports_a = before.get("ports") or [], after.get("ports") or []
    if [_port_identity(p) for p in ports_b] != [_port_identity(p) for p in ports_a]:
        out.append("fixes may only change a port's targetPort")
    return out
