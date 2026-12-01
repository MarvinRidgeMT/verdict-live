"""Bad probe: point a readiness or liveness probe at the wrong port/path, or make it too aggressive.

Which probe decides who gets hurt. A failing readiness probe keeps the new pod out of the
endpoints, so with 1 replica and maxUnavailable 0 the rollout stalls and the old pod keeps serving.
A failing liveness probe on an otherwise healthy container gets it killed and restarted: if
readiness still passes, the new pod has already replaced the old one, so users see errors in the
gaps between restarts. An over-eager liveness probe (no initial delay, threshold 1) kills a slow
starter such as the adservice JVM before it ever listens.
"""

from __future__ import annotations

from typing import Any

from faults.families._common import (
    Change,
    GetDoc,
    PlanError,
    container,
    container_path,
    deployment_targets,
    need_doc,
)
from faults.model import Component, Target
from faults.ops import Op, applied, set_path

LABELS = ("probe_misconfigured",)

PROBES = {"readiness": "readinessProbe", "liveness": "livenessProbe"}
HANDLERS = ("grpc", "httpGet", "tcpSocket")
TIMING_FIELDS = ("initialDelaySeconds", "timeoutSeconds", "periodSeconds", "failureThreshold")
# Smallest value the API server accepts for each timing field.
TIMING_MIN = {
    "initialDelaySeconds": 0,
    "timeoutSeconds": 1,
    "periodSeconds": 1,
    "failureThreshold": 1,
}
SET_KEYS = ("port", "path", *TIMING_FIELDS)
MAX_PORT = 65535

# Commit messages per change kind. {svc} is the Deployment, {probe} "readiness" or "liveness",
# {port} / {path} the new value.
MESSAGES = {
    "probe_port": (
        "move {svc} {probe} check to port {port}",
        "align {svc} health check port with service definition",
        "point {svc} {probe} check at port {port}",
        "fix {svc} health check port after port cleanup",
        "update {svc} {probe} port",
    ),
    "probe_path": (
        "use standard health endpoint for {svc} {probe} check",
        "switch {svc} {probe} check to {path}",
        "clean up {svc} health check path",
        "align {svc} {probe} endpoint with platform convention",
    ),
    "probe_timing": (
        "tighten probes after flaky deploy",
        "faster {probe} detection for {svc}",
        "tune {svc} {probe} timings",
        "reduce {svc} {probe} delay to speed up recovery",
        "make {svc} {probe} check more responsive",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "probe_misconfigured"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_set(changes: Any, problems: list[str]) -> None:
    if not isinstance(changes, dict) or not changes:
        problems.append("params.set must be a non-empty mapping")
        return
    extra = set(changes) - set(SET_KEYS)
    if extra:
        problems.append(f"unknown params.set keys {sorted(extra)}")
    if "port" in changes:
        port = changes["port"]
        if not _is_int(port) or not 1 <= port <= MAX_PORT:
            problems.append("params.set.port must be an int in 1..65535")
    if "path" in changes:
        path = changes["path"]
        if not isinstance(path, str) or not path.startswith("/"):
            problems.append("params.set.path must be a string starting with '/'")
    for key in TIMING_FIELDS:
        if key in changes and (not _is_int(changes[key]) or changes[key] < TIMING_MIN[key]):
            problems.append(f"params.set.{key} must be an int >= {TIMING_MIN[key]}")


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    if any(not t.container for t in targets):
        problems.append("targets must name a container")
    if params.get("probe") not in PROBES:
        problems.append(f"params.probe must be one of {sorted(PROBES)}")
    _check_set(params.get("set"), problems)
    extra = set(params) - {"probe", "set"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    return problems


def _handler(probe: dict[str, Any], ref: str) -> str:
    for name in HANDLERS:
        if name in probe:
            return name
    raise PlanError(f"{ref}: probe has no grpc/httpGet/tcpSocket handler with a port")


def _change_kind(changes: dict[str, Any]) -> str:
    if "port" in changes:
        return "probe_port"
    if "path" in changes:
        return "probe_path"
    return "probe_timing"


def _probe_ops(
    doc: dict[str, Any], cname: str | None, probe_key: str, changes: dict[str, Any], ref: str
) -> list[Op]:
    probe = container(doc, cname).get(probe_key)
    if not probe:
        raise PlanError(f"{ref}: container has no {probe_key}")
    wanted: list[tuple[tuple[str, ...], Any]] = []
    if "port" in changes:
        wanted.append(((_handler(probe, ref), "port"), changes["port"]))
    if "path" in changes:
        if "httpGet" not in probe:
            raise PlanError(f"{ref}: {probe_key} is not an httpGet probe, it has no path")
        wanted.append((("httpGet", "path"), changes["path"]))
    wanted += [((key,), changes[key]) for key in TIMING_FIELDS if key in changes]

    ops: list[Op] = []
    work = doc
    for sub, value in wanted:
        current: Any = container(work, cname)[probe_key]
        for seg in sub:
            current = current.get(seg) if isinstance(current, dict) else None
        if current == value:
            continue
        step = set_path(work, container_path(work, cname, probe_key, *sub), value)
        ops += step
        work = applied(work, step)
    return ops


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    which = component.params["probe"]
    changes = component.params["set"]
    ops = _probe_ops(doc, target.container, PROBES[which], changes, target.ref)
    context = {
        "svc": target.name,
        "probe": which,
        "port": str(changes.get("port", "")),
        "path": str(changes.get("path", "")),
    }
    return [
        Change(target=target, ops=tuple(ops), change_kind=_change_kind(changes), context=context)
    ]
