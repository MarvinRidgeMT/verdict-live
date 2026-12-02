"""Service dependency graph from the Online Boutique manifests (env *_ADDR = "host:port").

Used by grouping (only merge alerts on a shared dependency path), candidate generation
(causes on an alerting service or anything it calls) and relation fallbacks.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml

from evidence.config import REPO_ROOT

MANIFESTS = REPO_ROOT / "platform" / "manifests" / "boutique"
NAMESPACE = "boutique"
IGNORED = {"opentelemetrycollector", "otel-collector", "jaeger", "shoppingassistantservice"}


@cache
def calls(manifests_dir: Path = MANIFESTS) -> dict[str, frozenset[str]]:
    """{deployment: services it calls}."""
    docs = [
        d
        for path in sorted(manifests_dir.glob("*.yaml"))
        for d in yaml.safe_load_all(path.read_text(encoding="utf-8"))
        if isinstance(d, dict)
    ]
    cms = {d["metadata"]["name"]: d.get("data") or {} for d in docs if d.get("kind") == "ConfigMap"}
    out: dict[str, set[str]] = {}

    def add(deps: set[str], self_name: str, key: str, value: object) -> None:
        value = str(value or "")
        if key.endswith("_ADDR") and ":" in value:
            host = value.split(":", 1)[0].split(".", 1)[0]
            if host and host != self_name and host not in IGNORED:
                deps.add(host)

    for doc in docs:
        if doc.get("kind") != "Deployment":
            continue
        name = doc["metadata"]["name"]
        deps = out.setdefault(name, set())
        pod = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
        for c in pod.get("containers") or []:
            for env in c.get("env") or []:
                ref = (env.get("valueFrom") or {}).get("configMapKeyRef") or {}
                value = env.get("value") or cms.get(ref.get("name"), {}).get(ref.get("key"))
                add(deps, name, env.get("name", ""), value)
            for src in c.get("envFrom") or []:
                for k, v in cms.get((src.get("configMapRef") or {}).get("name"), {}).items():
                    add(deps, name, k, v)
    return {k: frozenset(v) for k, v in out.items()}


def services() -> frozenset[str]:
    g = calls()
    return frozenset(g) | frozenset(s for deps in g.values() for s in deps)


def downstream(service: str) -> frozenset[str]:
    """Everything `service` reaches directly or transitively."""
    g, seen, frontier = calls(), set(), {service}
    while frontier:
        nxt = {d for s in frontier for d in g.get(s, ())} - seen
        seen |= nxt
        frontier = nxt
    return frozenset(seen)


def upstream(service: str) -> frozenset[str]:
    """Everything that reaches `service` directly or transitively."""
    g, seen, frontier = calls(), set(), {service}
    while frontier:
        nxt = {s for s, deps in g.items() if deps & frontier} - seen
        seen |= nxt
        frontier = nxt
    return frozenset(seen)


def related(a: str, b: str) -> bool:
    """True when a and b sit on one dependency path (either direction) or are equal."""
    return a == b or b in downstream(a) or a in downstream(b)


def service_of_pod(pod: str) -> str | None:
    """cartservice-6b7d9c8f5-x2k4q -> cartservice (longest known service prefix)."""
    best = None
    for svc in services():
        if pod == svc or pod.startswith(svc + "-"):
            if best is None or len(svc) > len(best):
                best = svc
    return best
