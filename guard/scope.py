"""Build `incident_targets` from trusted data: alerting workloads plus what they reference.

The gate must not take scope from the agent's verdict (a prompt-injected agent would widen its
own scope). It takes the workloads named by the incident snapshot's alerts and expands each with
the objects that are part of running it, read from the manifests at the base rev:

- a Deployment: every Service whose selector matches its pod-template labels, and every
  ConfigMap its pods read (env configMapKeyRef, envFrom configMapRef, configMap and projected
  volumes)
- a Service: every Deployment its selector matches (and those Deployments' ConfigMaps)

Services are matched by selector, never by name: a same-named Service that selects other pods
stays out of scope.

Everything else (other services, RBAC, monitoring) stays out of scope and asks a human.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from guard.kinds import canonical_ref
from verify.shadow.manifests import parse_objects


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


def incident_scope(refs: Iterable[str], manifests: Mapping[str, str]) -> tuple[str, ...]:
    """`refs` plus the objects they reference, as canonical refs, in a stable order."""
    objects = {}
    for path, text in manifests.items():
        try:
            objects.update(parse_objects({path: text}))
        except Exception:  # noqa: BLE001 - a file we can't parse adds nothing to scope
            continue
    by_ref = {f"{k.kind}/{k.namespace}/{k.name}": obj for k, obj in objects.items()}
    out: list[str] = []

    def add(ref: str) -> None:
        if ref not in out:
            out.append(ref)

    def namespace_of(ref: str) -> str:
        return ref.split("/")[1]

    deployments = {r: o for r, o in by_ref.items() if r.startswith("Deployment/")}
    services = {r: o for r, o in by_ref.items() if r.startswith("Service/")}

    def add_deployment(ref: str) -> None:
        add(ref)
        dep = deployments.get(ref)
        if dep is None:
            return
        for svc_ref, svc in services.items():
            if namespace_of(svc_ref) == namespace_of(ref) and _selects(svc, dep):
                add(svc_ref)
        for cm in sorted(_configmaps(dep)):
            add(f"ConfigMap/{namespace_of(ref)}/{cm}")

    for raw in refs:
        ref = canonical_ref(raw)
        add(ref)
        if ref.startswith("Deployment/"):
            add_deployment(ref)
        elif ref.startswith("Service/") and ref in services:
            for dep_ref, dep in deployments.items():
                if namespace_of(dep_ref) == namespace_of(ref) and _selects(services[ref], dep):
                    add_deployment(dep_ref)
    return tuple(out)
