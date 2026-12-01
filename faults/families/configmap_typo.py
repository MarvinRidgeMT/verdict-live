"""ConfigMap value: change one value in the ConfigMap a Deployment reads an env var from.

Env from a ConfigMap is only read at pod start, so the edit alone changes nothing. The plan asks
the engine to restart the consuming Deployment too: a template-annotation bump in the same commit
(the GitOps way to roll pods after a config change) or `kubectl rollout restart` for drift.

Online Boutique's gRPC and Redis clients dial lazily, so a wrong host or port does not crash the
restarted pod: it passes its health check, replaces the old pod, and every request that needs the
dependency fails. The symptom shows up upstream (frontend 500s); the culprit is the ConfigMap.
"""

from __future__ import annotations

import re
from typing import Any

from faults.families._common import (Change, GetDoc, PlanError, container, deployment_targets,
                                     env_index, need_doc)
from faults.model import Component, Target
from faults.ops import pointer

LABELS = ("configmap_value_wrong",)

ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Commit messages per change kind. {svc} is the consuming Deployment, {dep} the dependency the
# value points at (redis, currencyservice, ...), {value} the new value.
MESSAGES = {
    # The host part of the address changed.
    "cm_value": (
        "point {svc} at new {dep} address",
        "move {svc} to new {dep} endpoint",
        "update {dep} host in {svc} config",
        "switch {svc} to renamed {dep} service",
        "update {svc} config for {dep} migration",
    ),
    # Only the port changed.
    "cm_port": (
        "update {dep} port for {svc}",
        "move {svc} to new {dep} port",
        "align {dep} port in {svc} config",
        "set {dep} address for {svc} to {value}",
    ),
    # The host was namespace-qualified.
    "cm_fqdn": (
        "fully qualify {dep} address for {svc}",
        "use namespaced {dep} hostname in {svc} config",
        "make {svc} {dep} address explicit",
        "qualify {dep} hostname with namespace",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "configmap_value_wrong"


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    env = params.get("env")
    if not isinstance(env, str) or not ENV_NAME.match(env):
        problems.append("params.env must be an environment variable name")
    value = params.get("value")
    if not isinstance(value, str) or not value or value != value.strip() or " " in value:
        problems.append("params.value must be a non-empty string without spaces")
    extra = set(params) - {"env", "value"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    return problems


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    env_name = str(component.params["env"])
    value = str(component.params["value"])
    deployment = need_doc(getdoc, target)
    cm_name, key = _configmap_ref(deployment, target, env_name)
    cm_target = Target("ConfigMap", target.namespace, cm_name)
    cm = need_doc(getdoc, cm_target)
    data = cm.get("data") or {}
    if key not in data:
        raise PlanError(f"{cm_target.ref} has no key {key!r}")
    old = str(data[key])
    if old == value:
        raise PlanError(f"{cm_target.ref} key {key!r} is already {value!r}")
    ops = ({"op": "replace", "path": pointer("data", key), "value": value},)
    return [Change(target=cm_target, ops=ops,
                   restart=Target("Deployment", target.namespace, target.name),
                   change_kind=_kind(old, value),
                   context={"svc": target.name, "dep": _dependency(env_name), "key": key,
                            "value": value})]


def _configmap_ref(deployment: dict[str, Any], target: Target, env_name: str) -> tuple[str, str]:
    cont = container(deployment, target.container)
    idx = env_index(cont, env_name)
    if idx is None:
        raise PlanError(f"env {env_name} not found in {target.ref}")
    ref = ((cont["env"][idx].get("valueFrom") or {}).get("configMapKeyRef") or {})
    if not ref.get("name") or not ref.get("key"):
        raise PlanError(f"env {env_name} is not backed by a ConfigMap")
    return str(ref["name"]), str(ref["key"])


def _dependency(env_name: str) -> str:
    """REDIS_ADDR -> redis, CURRENCY_SERVICE_ADDR -> currencyservice."""
    base = env_name.removesuffix("_ADDR")
    if base.endswith("_SERVICE"):
        return base.removesuffix("_SERVICE").replace("_", "").lower() + "service"
    return base.replace("_", "").lower()


def _split_addr(addr: str) -> tuple[str, str]:
    host, sep, port = addr.rpartition(":")
    return (host, port) if sep else (addr, "")


def _kind(old: str, new: str) -> str:
    old_host, old_port = _split_addr(old)
    new_host, new_port = _split_addr(new)
    if old_host == new_host and old_port != new_port:
        return "cm_port"
    if new_host.startswith(old_host + ".") and old_port == new_port:
        return "cm_fqdn"
    return "cm_value"
