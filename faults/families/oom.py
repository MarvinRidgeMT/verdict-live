"""OOM: lower a container's memory limit below its working set.

How far below decides the speed. Far below the startup footprint, the new pod is OOMKilled before
it is Ready, the rollout stalls and the old pod keeps serving. Slightly below, the pod passes
readiness, replaces the old one, and is OOMKilled later under load. The JVM in adservice sizes
its heap from the container limit, so it behaves differently from the Go, .NET, Node and Python
services.
"""

from __future__ import annotations

from typing import Any

from faults.families._common import (
    Change,
    GetDoc,
    check_quantity,
    deployment_targets,
    need_doc,
    resource_ops,
)
from faults.model import Component, Target

LABELS = ("memory_limit_too_low",)

# Commit messages for this change kind. {svc} is the Deployment name, {value} the new limit.
MESSAGES = {
    "memory_down": (
        "tune {svc} memory for cost savings",
        "right-size {svc} memory after usage review",
        "reduce {svc} memory limit to fit node budget",
        "align {svc} resources with capacity plan",
        "trim {svc} memory headroom",
        "lower {svc} memory limit to {value}",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "memory_limit_too_low"


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    check_quantity(params, "memory_limit", problems)
    extra = set(params) - {"memory_limit"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    return problems


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    limit = str(component.params["memory_limit"])
    ops = resource_ops(doc, target.container, "memory", limit=limit)
    return [
        Change(
            target=target,
            ops=tuple(ops),
            change_kind="memory_down",
            context={"svc": target.name, "value": limit},
        )
    ]
