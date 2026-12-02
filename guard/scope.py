"""Build `incident_targets` from trusted data: alerting workloads plus what they reference.

The gate must not take scope from the agent's verdict (a prompt-injected agent would widen its
own scope). It takes the workloads named by the incident snapshot's alerts and expands each with
the objects that are part of running it, read from the manifests at the base rev:

- a Deployment: the Service of the same name and every ConfigMap its pods read
  (env configMapKeyRef, envFrom configMapRef, configMap volumes)
- a Service: the Deployment of the same name (and that Deployment's ConfigMaps)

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
    return names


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

    for raw in refs:
        ref = canonical_ref(raw)
        add(ref)
        kind, _, rest = ref.partition("/")
        namespace, _, name = rest.partition("/")
        deployment = f"Deployment/{namespace}/{name}"
        if kind == "Service" and deployment in by_ref:
            add(deployment)
        if kind in ("Deployment", "Service"):
            service = f"Service/{namespace}/{name}"
            if service in by_ref:
                add(service)
            dep = by_ref.get(deployment)
            if dep is not None:
                for cm in sorted(_configmaps(dep)):
                    add(f"ConfigMap/{namespace}/{cm}")
    return tuple(out)
