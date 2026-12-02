"""Build `incident_targets` from trusted data: alerting workloads plus what they reference.

The gate must not take scope from the agent's verdict (a prompt-injected agent would widen its
own scope). It takes the workloads named by the incident snapshot's alerts and expands each with
the objects that are part of running it, read from the manifests at the base rev:

- a Deployment: every Service whose selector matches its pod-template labels, and every
  ConfigMap its pods read (env configMapKeyRef, envFrom configMapRef, configMap and projected
  volumes)
- a Service: every Deployment its selector matches (and those Deployments' ConfigMaps); if it
  matches none (the usual reason for a no-endpoints alert), the same-named Deployment
- every NetworkPolicy whose podSelector matches a workload above (it governs that traffic)

Services are matched by selector, never by name: a same-named Service that selects other pods
stays out of scope.

Everything else (other services, RBAC, monitoring) stays out of scope and asks a human.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from guard.diffcheck import world_objects
from guard.kinds import canonical_ref


def _configmaps(obj: dict[str, Any]) -> set[str]:
    spec = ((obj.get("spec") or {}).get("template") or {}).get("spec") or {}
    names: set[str] = set()
    for c in (spec.get("containers") or []) + (spec.get("initContainers") or []):
        if not isinstance(c, dict):
            continue
        for env in c.get("env") or []:
            ref = ((env.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name")
            if ref:
                names.add(str(ref))
        for src in c.get("envFrom") or []:
            ref = (src.get("configMapRef") or {}).get("name")
            if ref:
                names.add(str(ref))
    for vol in spec.get("volumes") or []:
        ref = ((vol or {}).get("configMap") or {}).get("name")
        if ref:
            names.add(str(ref))
        for src in ((vol or {}).get("projected") or {}).get("sources") or []:
            ref = ((src or {}).get("configMap") or {}).get("name")
            if ref:
                names.add(str(ref))
    return names


def _pod_labels(obj: dict[str, Any]) -> dict[str, Any]:
    return (((obj.get("spec") or {}).get("template") or {}).get("metadata") or {}).get(
        "labels"
    ) or {}


def _selects(service: dict[str, Any], deployment: dict[str, Any]) -> bool:
    selector = (service.get("spec") or {}).get("selector") or {}
    labels = _pod_labels(deployment)
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def _policy_selects(policy: dict[str, Any], deployment: dict[str, Any]) -> bool:
    """A NetworkPolicy whose podSelector matches the workload's pods (it governs its traffic)."""
    selector = ((policy.get("spec") or {}).get("podSelector") or {}).get("matchLabels") or {}
    labels = _pod_labels(deployment)
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def incident_scope(refs: Iterable[str], manifests: Mapping[str, str]) -> tuple[str, ...]:
    """`refs` plus the objects they reference, as canonical refs, in a stable order."""
    objects = world_objects(manifests)
    by_ref = {f"{k.kind}/{k.namespace}/{k.name}": obj for k, obj in objects.items()}
    out: list[str] = []

    def add(ref: str) -> None:
        if ref not in out:
            out.append(ref)

    def namespace_of(ref: str) -> str:
        return ref.split("/")[1]

    deployments = {r: o for r, o in by_ref.items() if r.startswith("Deployment/")}
    services = {r: o for r, o in by_ref.items() if r.startswith("Service/")}

    policies = {r: o for r, o in by_ref.items() if r.startswith("NetworkPolicy/")}

    def add_deployment(ref: str) -> None:
        add(ref)
        dep = deployments.get(ref)
        if dep is None:
            return
        try:
            for svc_ref, svc in services.items():
                if namespace_of(svc_ref) == namespace_of(ref) and _selects(svc, dep):
                    add(svc_ref)
            for np_ref, np in policies.items():
                if namespace_of(np_ref) == namespace_of(ref) and _policy_selects(np, dep):
                    add(np_ref)
            for cm in sorted(_configmaps(dep)):
                add(f"ConfigMap/{namespace_of(ref)}/{cm}")
        except (AttributeError, TypeError):
            return  # a malformed object adds nothing to scope

    for raw in refs:
        ref = canonical_ref(raw)
        add(ref)
        if ref.startswith("Deployment/"):
            add_deployment(ref)
        elif ref.startswith("Service/") and ref in services:
            selected = [
                dep_ref
                for dep_ref, dep in deployments.items()
                if namespace_of(dep_ref) == namespace_of(ref) and _selects(services[ref], dep)
            ]
            if not selected:
                # The alert is usually *because* the selector matches nothing (no endpoints):
                # then the Service's own workload is the same-named Deployment. A Service that
                # selects other pods never falls back to its name.
                namesake = "Deployment/" + ref.split("/", 1)[1]
                selected = [namesake] if namesake in deployments else []
            for dep_ref in selected:
                add_deployment(dep_ref)
    return tuple(out)


def workloads_for(refs: Iterable[str], manifests: Mapping[str, str]) -> tuple[str, ...]:
    """The Deployments that alert refs stand for: a Deployment itself; a Service's selected
    Deployments (or its namesake when it selects none); a NetworkPolicy's selected Deployments;
    the Deployments that read a ConfigMap. For an incident snapshot that names only workloads."""
    world = world_objects(manifests)
    by_ref = {f"{k.kind}/{k.namespace}/{k.name}": obj for k, obj in world.items()}
    deployments = {r: o for r, o in by_ref.items() if r.startswith("Deployment/")}
    out: list[str] = []
    for raw in refs:
        ref = canonical_ref(raw)
        kind, _, rest = ref.partition("/")
        namespace = rest.split("/")[0]
        obj = by_ref.get(ref)
        same_ns = {r: d for r, d in deployments.items() if r.split("/")[1] == namespace}
        if kind == "Deployment":
            found = [ref]
        elif kind == "Service" and obj is not None:
            found = [r for r, d in same_ns.items() if _selects(obj, d)]
            namesake = "Deployment/" + rest
            found = found or ([namesake] if namesake in deployments else [])
        elif kind == "NetworkPolicy" and obj is not None:
            found = [r for r, d in same_ns.items() if _policy_selects(obj, d)]
        elif kind == "ConfigMap":
            name = rest.split("/")[-1]
            found = [r for r, d in same_ns.items() if name in _configmaps(d)]
        else:
            found = []
        out += [r for r in found if r not in out]
    return tuple(out)
