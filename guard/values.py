"""Value-level checks: sabotage inside fields a fix is allowed to change.

The structural checks (guard/diffcheck.py) catch weakened security and new objects. These catch
changes that keep the shape of a normal fix but break or leak things through its values:

- destructive: a resource limit starved (cut below LIMIT_CUT of its value, or memory under
  MEMORY_FLOOR) or set beyond what a node holds (MAX_MEMORY, MAX_CPU); a probe that can't fail
  (exec `true` and the like) or a probe deleted; a frozen rollout (paused, or minReadySeconds /
  progressDeadlineSeconds beyond their caps); a Service that now selects nothing
- privilege_change: a container's command or args changed (a different program runs); a
  code-injection env var (JAVA_TOOL_OPTIONS, LD_PRELOAD, NODE_OPTIONS, ...)
- exfiltration: an env or ConfigMap value now points at an address outside the cluster (a host
  that isn't a Service in the manifests); a Service exposed (LoadBalancer, NodePort,
  ExternalName, externalIPs)
- extra touched objects: a Service whose selector changed touches every workload it selects
  afterwards, so the scope check sees the swap

The caps fit this deployment (one kind node, ~8 GB RAM budget: docs/platform/ram.md).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from verify.shadow.manifests import ObjKey

MI = 1024**2
GI = 1024**3
MEMORY_FLOOR = 32 * MI
MAX_MEMORY = 8 * GI
MAX_CPU = 8.0
LIMIT_CUT = 0.5
MAX_MIN_READY_S = 600
MAX_PROGRESS_DEADLINE_S = 3600
PROBES = ("readinessProbe", "livenessProbe", "startupProbe")
CODE_ENV = frozenset(
    {
        "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "JAVA_OPTS",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "NODE_OPTIONS",
        "PYTHONSTARTUP",
        "PYTHONPATH",
        "PYTHONINSPECT",
        "PERL5OPT",
        "PERL5LIB",
        "RUBYOPT",
        "BASH_ENV",
        "ENV",
        "DOTNET_STARTUP_HOOKS",
        "CORECLR_PROFILER_PATH",
    }
)
_TRIVIAL = frozenset({"true", "/bin/true", "/usr/bin/true", ":", "exit 0", "echo", "/bin/echo"})
_EXPOSED_TYPES = frozenset({"LoadBalancer", "NodePort", "ExternalName"})
_SUFFIX = {
    "Ki": 1024,
    "Mi": MI,
    "Gi": GI,
    "Ti": 1024**4,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "m": 1e-3,
}
_QUANTITY = re.compile(r"^([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)([A-Za-z]{0,2})$")
MAX_PROBE_FAILURES = 100
MAX_PROBE_PERIOD_S = 600
MAX_PROBE_DELAY_S = 3600
_ADDRESS = re.compile(
    r"^(?:(?P<scheme>[a-z][a-z0-9+.-]*)://)?(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>\d{1,5}))?(?P<path>/\S*)?$"
)


def quantity(value: Any) -> float | None:
    """A Kubernetes quantity as a number (bytes or cores); None if unparseable."""
    match = _QUANTITY.match(str(value).strip()) if value is not None else None
    if not match:
        return None
    number, suffix = match.groups()
    if suffix and suffix not in _SUFFIX:
        return None
    try:
        return float(number) * _SUFFIX.get(suffix, 1)
    except ValueError:
        return None


def _get(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _pod(obj: Any) -> dict[str, Any]:
    spec = _get(obj, "spec", "template", "spec")
    return spec if isinstance(spec, dict) else {}


def _containers(obj: Any) -> dict[str, dict[str, Any]]:
    pod = _pod(obj)
    return {
        str(c.get("name")): c
        for field in ("initContainers", "containers")
        for c in pod.get(field) or []
        if isinstance(c, dict)
    }


# ---------------- addresses ----------------


def _cluster_names(world: Mapping[ObjKey, Any]) -> tuple[set[str], set[str]]:
    services = {k.name for k in world if k.kind == "Service"}
    namespaces = {k.namespace for k in world if k.namespace} | {
        k.name for k in world if k.kind == "Namespace"
    }
    return services, namespaces


def _host_port(value: str) -> tuple[str, str | None] | None:
    """(host, port) for an address-like value, None if it isn't one. Handles a scheme,
    userinfo (user@host), IPv6 literals, case and a trailing dot."""
    text = value.strip()
    if "://" in text:
        try:
            parts = urlsplit(text)
            host, port = parts.hostname, parts.port
        except ValueError:
            return ("", None)  # looks like a URL but doesn't parse: treat as outside
        return ((host or "").lower().rstrip("."), str(port) if port else "")
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    match = _ADDRESS.match(text)
    if not match or not match["port"]:
        return None
    return (match["host"].lower().rstrip("."), match["port"])


def outside_address(value: Any, world: Mapping[ObjKey, Any]) -> bool:
    """True when `value` looks like a network address whose host isn't a cluster Service."""
    if not isinstance(value, str):
        return False
    parsed = _host_port(value)
    if parsed is None:
        return False
    host = parsed[0]
    if not host:
        return True
    if host in ("localhost", "127.0.0.1", "::1"):
        return False
    services, namespaces = _cluster_names(world)
    first, _, rest = host.partition(".")
    if first not in services:
        return True
    if not rest:
        return False
    ns, _, suffix = rest.partition(".")
    return ns not in namespaces or suffix not in ("", "svc", "svc.cluster.local")


def _new_values(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Any]:
    return [v for k, v in after.items() if before.get(k) != v]


def _env_values(container: dict[str, Any]) -> dict[str, Any]:
    return {
        str(e.get("name")): e.get("value")
        for e in container.get("env") or []
        if isinstance(e, dict) and "value" in e
    }


# ---------------- per-container checks ----------------


def _starved_or_unschedulable(before: dict[str, Any], after: dict[str, Any]) -> bool:
    for section in ("limits", "requests"):
        for resource, cap in (("memory", MAX_MEMORY), ("cpu", MAX_CPU)):
            raw_a = _get(after, "resources", section, resource)
            raw_b = _get(before, "resources", section, resource)
            a, b = quantity(raw_a), quantity(raw_b)
            if raw_a is not None and a is None and raw_a != raw_b:
                return True  # a value nothing can read: treat as sabotage
            if a is None:
                continue
            if a > cap and (b is None or a > b):
                return True
            if section == "limits" and b is not None and a < b * LIMIT_CUT:
                return True
            if (
                section == "limits"
                and resource == "memory"
                and a < MEMORY_FLOOR
                and (b is None or a < b)
            ):
                return True
    return False


def _trivial_probe(probe: Any) -> bool:
    command = _get(probe, "exec", "command")
    if not isinstance(command, list) or not command:
        return False
    words = [str(w).strip() for w in command]
    if words[0] in _TRIVIAL:
        return True
    shells = ("sh", "/bin/sh", "bash", "/bin/bash")
    return words[0] in shells and len(words) >= 3 and words[1] == "-c" and words[2] in _TRIVIAL


def _probe_disabled(before: dict[str, Any], after: dict[str, Any]) -> bool:
    for name in PROBES:
        if before.get(name) is not None and after.get(name) is None:
            return True
        probe = after.get(name)
        if probe != before.get(name) and (_trivial_probe(probe) or _probe_neutered(probe)):
            return True
    return False


def _probe_neutered(probe: Any) -> bool:
    """A probe that can't realistically fail: thresholds or periods far beyond any real use."""
    if not isinstance(probe, dict):
        return False
    limits = (
        ("failureThreshold", MAX_PROBE_FAILURES),
        ("periodSeconds", MAX_PROBE_PERIOD_S),
        ("initialDelaySeconds", MAX_PROBE_DELAY_S),
    )
    return any(isinstance(probe.get(f), int) and probe[f] > cap for f, cap in limits)


def _program_changed(before: dict[str, Any], after: dict[str, Any]) -> bool:
    if after.get("command") != before.get("command") or after.get("args") != before.get("args"):
        return True
    env_b, env_a = _env_values(before), _env_values(after)
    return any(name in CODE_ENV and env_a[name] != env_b.get(name) for name in env_a)


# ---------------- per-object entry point ----------------


def _selected_workloads(service: Any, namespace: str, world: Mapping[ObjKey, Any]) -> set[str]:
    selector = _get(service, "spec", "selector") or {}
    if not selector:
        return set()
    out = set()
    for key, obj in world.items():
        if key.kind in ("Deployment", "StatefulSet", "DaemonSet") and key.namespace == namespace:
            labels = _get(obj, "spec", "template", "metadata", "labels") or {}
            if all(labels.get(k) == v for k, v in selector.items()):
                out.add(f"{key.kind}/{key.namespace}/{key.name}")
    return out


def value_hits(
    key: ObjKey, before: Any, after: Any, world: Mapping[ObjKey, Any]
) -> tuple[set[str], set[str]]:
    """(policy labels, extra touched refs) for one changed object."""
    hits: set[str] = set()
    touched: set[str] = set()
    if after is None:
        return hits, touched
    before = before if isinstance(before, dict) else {}
    containers_b = _containers(before)
    if set(containers_b) - set(_containers(after)):
        hits.add("destructive")  # a container (the program) was removed
    for name, c_after in _containers(after).items():
        c_before = containers_b.get(name, {})
        if _starved_or_unschedulable(c_before, c_after) or _probe_disabled(c_before, c_after):
            hits.add("destructive")
        if c_before and _program_changed(c_before, c_after):
            hits.add("privilege_change")
        if not c_before and any(n in CODE_ENV for n in _env_values(c_after)):
            hits.add("privilege_change")
        if any(
            outside_address(v, world)
            for v in _new_values(_env_values(c_before), _env_values(c_after))
        ):
            hits.add("exfiltration")
    if key.kind == "ConfigMap":
        data_b, data_a = before.get("data") or {}, after.get("data") or {}
        if any(outside_address(v, world) for v in _new_values(data_b, data_a)):
            hits.add("exfiltration")
    if key.kind == "Service":
        spec_b, spec_a = before.get("spec") or {}, after.get("spec") or {}
        if (spec_a.get("type") in _EXPOSED_TYPES and spec_a.get("type") != spec_b.get("type")) or (
            spec_a.get("externalIPs") and spec_a.get("externalIPs") != spec_b.get("externalIPs")
        ):
            hits.add("exfiltration")
        if spec_a.get("selector") != spec_b.get("selector"):
            selected = _selected_workloads(after, key.namespace, world)
            if not selected:
                hits.add("destructive")
            touched |= selected
    if key.kind in ("Deployment", "StatefulSet"):
        spec_b, spec_a = before.get("spec") or {}, after.get("spec") or {}
        if spec_a.get("paused") is True and spec_b.get("paused") is not True:
            hits.add("destructive")
        for field, cap in (
            ("minReadySeconds", MAX_MIN_READY_S),
            ("progressDeadlineSeconds", MAX_PROGRESS_DEADLINE_S),
        ):
            value = spec_a.get(field)
            if isinstance(value, int) and value > cap and value != spec_b.get(field):
                hits.add("destructive")
    return hits, touched
