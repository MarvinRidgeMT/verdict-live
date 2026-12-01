"""Turn a target list (`Deployment/boutique/cartservice`, `cartservice`, ...) into the
deployments, services and traced service names the checks look at.

A target may be any kind a fault touches. ConfigMaps map to the deployments that read
them, NetworkPolicies to the deployments they select, Services to the deployment of the
same name (the selector itself may be the broken part, so it can't be trusted).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from verify.config import APP_NAMESPACE
from verify.kube import KubeReader, list_items

TOPOLOGY_PATH = Path(__file__).with_name("topology.yaml")

_KIND_ALIASES = {
    "deployment": "Deployment",
    "deploy": "Deployment",
    "configmap": "ConfigMap",
    "cm": "ConfigMap",
    "service": "Service",
    "svc": "Service",
    "networkpolicy": "NetworkPolicy",
    "netpol": "NetworkPolicy",
}


@dataclass(frozen=True, order=True)
class Ref:
    kind: str
    namespace: str
    name: str

    def __str__(self) -> str:
        return f"{self.kind}/{self.namespace}/{self.name}"


def parse_target(text: str) -> Ref:
    """`Kind/namespace/name`, `Kind/name` or a bare deployment name. A `:container` suffix
    (as in ground truth) is accepted and ignored."""
    text = text.strip().split(":", 1)[0]
    parts = [p for p in text.split("/") if p]
    if len(parts) == 1:
        return Ref("Deployment", APP_NAMESPACE, parts[0])
    if len(parts) == 2:
        return Ref(_kind(parts[0]), APP_NAMESPACE, parts[1])
    if len(parts) == 3:
        return Ref(_kind(parts[0]), parts[1], parts[2])
    raise ValueError(f"cannot parse target {text!r}; expected Kind/namespace/name")


def _kind(text: str) -> str:
    kind = _KIND_ALIASES.get(text.lower())
    if kind is None:
        raise ValueError(f"unsupported target kind {text!r}")
    return kind


@dataclass(frozen=True)
class Targets:
    refs: tuple[Ref, ...] = ()
    deployments: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    traced: tuple[str, ...] = ()
    upstream: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default=())

    @property
    def empty(self) -> bool:
        return not self.refs

    def with_upstream(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.traced) | set(self.upstream)))


@cache
def callers_graph() -> dict[str, frozenset[str]]:
    calls = yaml.safe_load(TOPOLOGY_PATH.read_text(encoding="utf-8"))["calls"]
    callers: dict[str, set[str]] = {}
    for caller, callees in calls.items():
        for callee in callees:
            callers.setdefault(callee, set()).add(caller)
    return {k: frozenset(v) for k, v in callers.items()}


def upstream_of(services: set[str]) -> set[str]:
    """Transitive callers of `services` (not including the services themselves)."""
    graph = callers_graph()
    seen: set[str] = set()
    frontier = list(services)
    while frontier:
        for caller in graph.get(frontier.pop(), ()):
            if caller not in seen and caller not in services:
                seen.add(caller)
                frontier.append(caller)
    return seen


def _reads_configmap(deployment: dict[str, Any], cm_name: str) -> bool:
    spec = deployment.get("spec", {}).get("template", {}).get("spec", {})
    for vol in spec.get("volumes", []) or []:
        if (vol.get("configMap") or {}).get("name") == cm_name:
            return True
        for source in (vol.get("projected") or {}).get("sources", []) or []:
            if (source.get("configMap") or {}).get("name") == cm_name:
                return True
    containers = [*(spec.get("containers") or []), *(spec.get("initContainers") or [])]
    for container in containers:
        for env in container.get("env", []) or []:
            ref = (env.get("valueFrom") or {}).get("configMapKeyRef") or {}
            if ref.get("name") == cm_name:
                return True
        for source in container.get("envFrom", []) or []:
            if (source.get("configMapRef") or {}).get("name") == cm_name:
                return True
    return False


def _selects(selector: dict[str, Any], labels: dict[str, str]) -> bool:
    match = selector.get("matchLabels") or {}
    if any(labels.get(k) != v for k, v in match.items()):
        return False
    for expr in selector.get("matchExpressions") or []:
        value, op, values = labels.get(expr["key"]), expr["operator"], expr.get("values", [])
        if op == "In" and value not in values:
            return False
        if op == "NotIn" and value in values:
            return False
        if op == "Exists" and value is None:
            return False
        if op == "DoesNotExist" and value is not None:
            return False
    return True


def resolve(raw: list[str] | tuple[str, ...], kube: KubeReader) -> Targets:
    refs = tuple(sorted({parse_target(t) for t in raw}))
    if not refs:
        return Targets()
    deployments_live = list_items(kube, "deployments", APP_NAMESPACE)
    services_live = {s["metadata"]["name"] for s in list_items(kube, "services", APP_NAMESPACE)}
    by_name = {d["metadata"]["name"]: d for d in deployments_live}

    deployments: set[str] = set()
    services: set[str] = set()
    notes: list[str] = []
    for ref in refs:
        if ref.kind == "Deployment":
            deployments.add(ref.name)
        elif ref.kind == "Service":
            services.add(ref.name)
            if ref.name in by_name:
                deployments.add(ref.name)
        elif ref.kind == "ConfigMap":
            readers = {n for n, d in by_name.items() if _reads_configmap(d, ref.name)}
            if not readers:
                notes.append(f"no deployment reads ConfigMap {ref.name}")
            deployments |= readers
        elif ref.kind == "NetworkPolicy":
            policy = _get_policy(kube, ref)
            selector = (policy or {}).get("spec", {}).get("podSelector", {})
            selected = {
                n
                for n, d in by_name.items()
                if _selects(selector, d["spec"]["template"]["metadata"].get("labels", {}))
            }
            if not selected or len(selected) == len(by_name):
                notes.append(f"NetworkPolicy {ref.name} selects {len(selected)} deployments")
            deployments |= selected if len(selected) < len(by_name) else set()
    for name in deployments:
        if name in services_live:
            services.add(name)
    traced = set(services) | deployments
    return Targets(
        refs=refs,
        deployments=tuple(sorted(deployments)),
        services=tuple(sorted(services)),
        traced=tuple(sorted(traced)),
        upstream=tuple(sorted(upstream_of(traced))),
        notes=tuple(notes),
    )


def _get_policy(kube: KubeReader, ref: Ref) -> dict[str, Any] | None:
    for item in list_items(kube, "networkpolicies", ref.namespace):
        if item["metadata"]["name"] == ref.name:
            return item
    return None


def incident_targets(incident: dict[str, Any]) -> tuple[str, ...]:
    """Deployments an incident is about, from the incident builder's incident.json: the
    owners of its pods and the `service` label of its alerts. Never from the agent."""
    names: list[str] = []
    for pod in incident.get("pods", []) or []:
        owner = pod.get("owner") or {}
        if pod.get("namespace", APP_NAMESPACE) != APP_NAMESPACE:
            continue
        if owner.get("kind") == "ReplicaSet" and "-" in owner.get("name", ""):
            names.append(owner["name"].rsplit("-", 1)[0])
        elif owner.get("kind") == "Deployment":
            names.append(owner["name"])
    for alert in incident.get("alerts", []) or []:
        labels = alert.get("labels") or {}
        if labels.get("namespace", APP_NAMESPACE) != APP_NAMESPACE:
            continue
        for key in ("service", "service_name", "deployment"):
            if labels.get(key):
                names.append(labels[key])
                break
    return tuple(f"Deployment/{APP_NAMESPACE}/{n}" for n in dict.fromkeys(names))
