"""Service dependency graph built from the GitOps manifests (platform/manifests/boutique).

An edge A -> B means A's Deployment has an environment variable ending in `_ADDR` whose value
(inline, or from a ConfigMap key) is `B:<port>` and B is a Service in the same manifests. A cause
"sits on" a service (`service_of`); it explains alerts on that service and on every service that
calls it, directly or transitively.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

NAMESPACE = "boutique"
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "platform" / "manifests" / "boutique"
SERVICE_KINDS = {"Deployment", "Service", "Endpoints", "EndpointSlice", "NetworkPolicy", "Pod"}


def _docs(directory: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(doc, dict) and doc.get("kind"):
                out.append(doc)
    return out


def _host(value: str) -> str | None:
    host, sep, port = value.rpartition(":")
    return host if sep and port.isdigit() and host else None


def _env_values(deploy: dict[str, Any], configmaps: dict[str, dict[str, str]]) -> list[str]:
    values: list[str] = []
    for container in deploy["spec"]["template"]["spec"].get("containers", []):
        for env in container.get("env", []) or []:
            if not str(env.get("name", "")).endswith("_ADDR"):
                continue
            if "value" in env:
                values.append(str(env["value"]))
                continue
            ref = (env.get("valueFrom") or {}).get("configMapKeyRef") or {}
            value = configmaps.get(ref.get("name", ""), {}).get(ref.get("key", ""))
            if value is not None:
                values.append(str(value))
    return values


def _configmap_users(deploy: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for container in deploy["spec"]["template"]["spec"].get("containers", []):
        for env in container.get("env", []) or []:
            ref = (env.get("valueFrom") or {}).get("configMapKeyRef")
            if ref:
                names.add(ref.get("name", ""))
        for src in container.get("envFrom", []) or []:
            if src.get("configMapRef"):
                names.add(src["configMapRef"].get("name", ""))
    return names


@dataclass(frozen=True)
class DepGraph:
    edges: dict[str, frozenset[str]]
    configmap_owner: dict[str, str]

    @classmethod
    def from_manifests(cls, directory: Path = DEFAULT_DIR) -> DepGraph:
        docs = _docs(directory)
        services = {d["metadata"]["name"] for d in docs if d["kind"] == "Service"}
        configmaps = {
            d["metadata"]["name"]: {k: str(v) for k, v in (d.get("data") or {}).items()}
            for d in docs
            if d["kind"] == "ConfigMap"
        }
        edges: dict[str, frozenset[str]] = {s: frozenset() for s in services}
        users: dict[str, set[str]] = {}
        for deploy in (d for d in docs if d["kind"] == "Deployment"):
            name = deploy["metadata"]["name"]
            hosts = {_host(v) for v in _env_values(deploy, configmaps)}
            edges[name] = frozenset(h for h in hosts if h in services and h != name)
            for cm in _configmap_users(deploy):
                users.setdefault(cm, set()).add(name)
        owner = {cm: next(iter(u)) for cm, u in users.items() if len(u) == 1}
        return cls(edges=edges, configmap_owner=owner)

    @property
    def services(self) -> frozenset[str]:
        return frozenset(self.edges)

    def calls(self, service: str) -> frozenset[str]:
        return self.edges.get(service, frozenset())

    def deps(self, service: str) -> frozenset[str]:
        seen: set[str] = set()
        stack = list(self.calls(service))
        while stack:
            nxt = stack.pop()
            if nxt in seen or nxt == service:
                continue
            seen.add(nxt)
            stack.extend(self.calls(nxt))
        return frozenset(seen)

    def service_of(self, target_resource: str) -> str | None:
        """The service a cause on `Kind/namespace/name` sits on, or None if it sits on none.

        NetworkPolicies follow Online Boutique's convention of being named after the service
        they guard; ConfigMaps map to the single Deployment that reads them.
        """
        parts = target_resource.split("/")
        if len(parts) != 3 or parts[1] != NAMESPACE:
            return None
        kind, _, name = parts
        if kind == "ConfigMap":
            return self.configmap_owner.get(name)
        if kind in SERVICE_KINDS and name in self.edges:
            return name
        return None

    def to_prompt(self) -> str:
        lines = [
            f"{s} -> {', '.join(sorted(self.edges[s]))}"
            for s in sorted(self.edges)
            if self.edges[s]
        ]
        leaves = sorted(s for s in self.edges if not self.edges[s])
        lines.append(f"(calls nothing in the namespace: {', '.join(leaves)})")
        return "\n".join(lines)
