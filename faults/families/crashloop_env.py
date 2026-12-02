"""Environment variable errors in a Deployment's container spec.

Three modes:
  remove  delete a variable the program requires
  rename  change its name (a misspelling), so the required name is missing
  set     replace it with a plain value (dropping any valueFrom), e.g. a wrong host or port

What happens next depends on the program, not on the mode. In Online Boutique v0.10.7 a missing
*_SERVICE_ADDR makes frontend and checkoutservice panic at startup, and recommendationservice
raises; the new pod crash-loops, the rollout stalls and the old pod keeps serving. A wrong address
does not crash anything: gRPC clients dial lazily, the pod is Ready and replaces the old one, and
every request that needs that dependency fails. adservice parses PORT with Integer.parseInt, so a
non-numeric PORT crashes the JVM at startup even though the label is a wrong value.
"""

from __future__ import annotations

import re
from typing import Any

from faults.families._common import (
    Change,
    GetDoc,
    PlanError,
    container,
    container_path,
    deployment_targets,
    env_index,
    need_doc,
)
from faults.model import Component, Target
from faults.ops import Op

LABELS = ("missing_env_var", "wrong_env_value")

MODES = ("remove", "rename", "set")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED = {
    "remove": {"mode", "env"},
    "rename": {"mode", "env", "new_name"},
    "set": {"mode", "env", "value"},
}

# Commit messages per change kind. {svc} is the Deployment, {env} the variable, {dep} the service an
# *_ADDR variable points to, {value} the new value and {new_name} the new variable name.
MESSAGES = {
    "env_remove": (
        "clean up unused env on {svc}",
        "drop stale {env} from {svc}",
        "remove leftover {dep} setting from {svc} manifest",
        "simplify {svc} env block",
        "prune {svc} environment variables",
    ),
    "env_rename": (
        "rename {svc} {dep} address variable",
        "standardize env var naming in {svc}",
        "shorten {svc} env var names",
        "rename {env} to {new_name} in {svc}",
        "align {svc} env names with config conventions",
    ),
    "env_addr_set": (
        "update {dep} address in {svc}",
        "point {svc} at {value}",
        "switch {svc} to new {dep} endpoint",
        "move {svc} {dep} address to {value}",
        "use updated {dep} address for {svc}",
    ),
    "env_value_set": (
        "set {env} explicitly for {svc}",
        "update {svc} {env} setting",
        "make {svc} {env} match the container port spec",
        "align {svc} {env} with the Service definition",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "wrong_env_value" if params.get("mode") == "set" else "missing_env_var"


def _check_name(params: dict[str, Any], key: str, problems: list[str]) -> None:
    value = params.get(key)
    if not isinstance(value, str) or not _ENV_NAME.match(value):
        problems.append(f"params.{key} must be an environment variable name")


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    if any(not t.container for t in targets):
        problems.append("targets must name a container")
    mode = params.get("mode")
    if mode not in MODES:
        problems.append(f"params.mode must be one of {MODES}")
        return problems
    _check_name(params, "env", problems)
    if mode == "rename":
        _check_name(params, "new_name", problems)
        if params.get("new_name") == params.get("env"):
            problems.append("params.new_name must differ from params.env")
    if mode == "set" and not isinstance(params.get("value"), str):
        problems.append("params.value must be a string")
    extra = set(params) - _ALLOWED[mode]
    if extra:
        problems.append(f"unknown params for mode {mode}: {sorted(extra)}")
    return problems


def dependency_name(env: str) -> str:
    """CART_SERVICE_ADDR -> cartservice, REDIS_ADDR -> redis, PORT -> port."""
    base = env[: -len("_ADDR")] if env.endswith("_ADDR") else env
    if base.endswith("_SERVICE"):
        return base[: -len("_SERVICE")].replace("_", "").lower() + "service"
    return base.replace("_", "").lower()


def _ops(doc: dict[str, Any], target: Target, params: dict[str, Any]) -> tuple[list[Op], str]:
    cont = container(doc, target.container)
    env = params["env"]
    idx = env_index(cont, env)
    if idx is None:
        raise PlanError(f"{target.ref}: env {env!r} not set on container {target.container!r}")
    path = container_path(doc, target.container, "env", idx)
    mode = params["mode"]
    if mode == "remove":
        return [{"op": "remove", "path": path}], "env_remove"
    if mode == "rename":
        new_name = params["new_name"]
        if env_index(cont, new_name) is not None:
            raise PlanError(f"{target.ref}: env {new_name!r} already exists")
        return [{"op": "replace", "path": path + "/name", "value": new_name}], "env_rename"
    entry = {"name": env, "value": str(params["value"])}
    current = cont["env"][idx]
    if "valueFrom" not in current and str(current.get("value")) == entry["value"]:
        raise PlanError(f"{target.ref}: env {env!r} already has value {entry['value']!r}")
    kind = "env_addr_set" if env.endswith("_ADDR") else "env_value_set"
    return [{"op": "replace", "path": path, "value": entry}], kind


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    params = component.params
    ops, kind = _ops(doc, target, params)
    context = {"svc": target.name, "env": params["env"], "dep": dependency_name(params["env"])}
    if "new_name" in params:
        context["new_name"] = params["new_name"]
    if "value" in params:
        context["value"] = str(params["value"])
    return [Change(target=target, ops=tuple(ops), change_kind=kind, context=context)]
