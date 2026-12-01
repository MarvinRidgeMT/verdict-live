"""Shared types and helpers for family modules.

A family module exposes:
  LABELS                      root-cause labels it can produce
  cause_label(params) -> str  the label a given parameter set produces
  check_params(params, targets) -> list[str]   problems (empty when valid)
  plan(component, target, getdoc) -> list[Change]

`getdoc(target)` returns the current object (the Git document for `commit`, the live object for
`drift`) or None if it doesn't exist. `plan` is pure: it never touches Git or the cluster.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from faults.model import Component, Target
from faults.ops import Op, applied, parse_quantity, pointer, set_path

GetDoc = Callable[[Target], dict[str, Any] | None]


class PlanError(RuntimeError):
    pass


@dataclass(frozen=True)
class Change:
    target: Target
    ops: tuple[Op, ...] = ()
    new_object: dict[str, Any] | None = None
    restart: Target | None = None
    change_kind: str = "generic"
    context: dict[str, str] = field(default_factory=dict)


def need_doc(getdoc: GetDoc, target: Target) -> dict[str, Any]:
    doc = getdoc(target)
    if doc is None:
        raise PlanError(f"{target.ref} not found")
    return doc


def container_index(doc: dict[str, Any], name: str | None) -> int:
    containers = doc["spec"]["template"]["spec"]["containers"]
    if name is None:
        return 0
    for i, c in enumerate(containers):
        if c.get("name") == name:
            return i
    raise PlanError(f"container {name!r} not found in {doc['metadata']['name']}")


def container_path(doc: dict[str, Any], name: str | None, *rest: str | int) -> str:
    return pointer("spec", "template", "spec", "containers", container_index(doc, name), *rest)


def container(doc: dict[str, Any], name: str | None) -> dict[str, Any]:
    return doc["spec"]["template"]["spec"]["containers"][container_index(doc, name)]


def env_index(cont: dict[str, Any], env_name: str) -> int | None:
    for i, e in enumerate(cont.get("env") or []):
        if e.get("name") == env_name:
            return i
    return None


def resource_ops(doc: dict[str, Any], cname: str | None, resource: str, *, limit: str | None = None,
                 request: str | None = None) -> list[Op]:
    """Set a limit and/or request, keeping request <= limit so the API server accepts it."""
    cont = container(doc, cname)
    res = cont.get("resources") or {}
    cur_req = (res.get("requests") or {}).get(resource)
    cur_lim = (res.get("limits") or {}).get(resource)
    new_lim = limit if limit is not None else cur_lim
    new_req = request if request is not None else cur_req
    if new_lim is not None and new_req is not None:
        if limit is not None and parse_quantity(new_req) > parse_quantity(new_lim):
            new_req = new_lim        # lowering a limit drags the request down with it
        elif request is not None and parse_quantity(new_req) > parse_quantity(new_lim):
            new_lim = new_req        # raising a request drags the limit up with it
    ops: list[Op] = []
    work = doc
    for sub, value, old in (("limits", new_lim, cur_lim), ("requests", new_req, cur_req)):
        if value is not None and value != old:
            step = set_path(work, container_path(work, cname, "resources", sub, resource), value)
            ops += step
            work = applied(work, step)
    return ops


def check_quantity(params: dict[str, Any], key: str, problems: list[str]) -> None:
    try:
        parse_quantity(params[key])
    except (KeyError, ValueError):
        problems.append(f"params.{key} must be a Kubernetes quantity")


def deployment_targets(targets: tuple[Target, ...], problems: list[str]) -> None:
    if any(t.kind != "Deployment" for t in targets):
        problems.append("targets must be Deployments")


def svc_name(target: Target) -> str:
    return target.name


def component_context(component: Component, target: Target) -> dict[str, str]:
    return {"svc": svc_name(target)}
