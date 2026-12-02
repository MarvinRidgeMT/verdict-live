"""Stuck rollout: a Deployment change whose new pods can never take over.

Three mechanisms, chosen by `params.mode`:

  image_tag  the image points at a tag that doesn't exist (no "v", an -rc suffix, a typo), so the
             new pod sits in ErrImagePull / ImagePullBackOff.
  requests   requests no node can satisfy (cpu "2000" where someone meant 2000m, memory 12Gi on
             an ~8GB kind node), so the new pod stays Pending.
  paused     spec.paused is set and the pod template changes in the same edit, so the controller
             never creates the new ReplicaSet: updatedReplicas stays 0.

Every Deployment has one replica and the default RollingUpdate (maxUnavailable 0), so in all three
modes the OLD pod keeps serving. Users are not hurt; the signal is the stalled rollout.
"""

from __future__ import annotations

import re
from typing import Any

from faults.families._common import (
    Change,
    GetDoc,
    PlanError,
    check_quantity,
    container,
    container_path,
    deployment_targets,
    need_doc,
    resource_ops,
)
from faults.model import Component, Target
from faults.ops import Op, applied, pointer, set_path

LABELS = ("bad_image_tag", "unschedulable_resources", "rollout_strategy_blocks")

MODE_LABELS = {
    "image_tag": "bad_image_tag",
    "requests": "unschedulable_resources",
    "paused": "rollout_strategy_blocks",
}

MODE_PARAMS = {
    "image_tag": ({"tag"}, set()),  # (required, optional)
    "requests": (set(), {"cpu", "memory"}),
    "paused": ({"cpu_request"}, set()),
}

# Commit messages per change kind. {svc} is the Deployment name; {tag} the new image tag;
# {value} the new request(s).
MESSAGES = {
    "image_bump": (
        "bump {svc} to {tag}",
        "pin {svc} image to {tag}",
        "update {svc} image tag to {tag}",
        "roll {svc} forward to {tag}",
        "deploy {svc} {tag}",
    ),
    "requests_up": (
        "give {svc} more headroom for peak traffic",
        "raise {svc} requests ahead of the weekend sale",
        "reserve more capacity for {svc}",
        "increase {svc} resource requests after load review",
        "bump {svc} requests to {value}",
    ),
    "pause_rollout": (
        "pause {svc} rollout during migration",
        "hold {svc} rollout for canary review",
        "freeze {svc} deploys while the db migration runs",
        "stage {svc} cpu request change, hold rollout until sign-off",
    ),
}

# Docker tag grammar: [A-Za-z0-9_][A-Za-z0-9_.-]{0,127}
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def cause_label(params: dict[str, Any]) -> str:
    # An unknown mode is reported by check_params; "unknown" keeps validate from crashing.
    return MODE_LABELS.get(params.get("mode"), "unknown")


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    mode = params.get("mode")
    if mode not in MODE_PARAMS:
        problems.append(f"params.mode must be one of {sorted(MODE_PARAMS)}")
        return problems
    required, optional = MODE_PARAMS[mode]
    present = set(params) - {"mode"}
    missing = required - present
    if missing:
        problems.append(f"mode {mode} needs params {sorted(missing)}")
    extra = present - required - optional
    if extra:
        problems.append(f"unknown params for mode {mode}: {sorted(extra)}")
    if mode == "image_tag" and "tag" in params:
        tag = params["tag"]
        if not isinstance(tag, str) or not _TAG.match(tag):
            problems.append("params.tag must be a valid image tag string")
    elif mode == "requests":
        if not present & optional:
            problems.append("mode requests needs cpu and/or memory")
        for key in sorted(present & optional):
            check_quantity(params, key, problems)
    elif mode == "paused" and "cpu_request" in params:
        check_quantity(params, "cpu_request", problems)
    return problems


def split_image(ref: str) -> tuple[str, str | None]:
    """'repo/name:tag@sha256:...' -> ('repo/name', 'tag'). A registry port is not a tag."""
    ref = ref.split("@", 1)[0]
    slash, colon = ref.rfind("/"), ref.rfind(":")
    if colon > slash:
        return ref[:colon], ref[colon + 1 :]
    return ref, None


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    params = component.params
    mode = params.get("mode")
    if mode == "image_tag":
        return [_plan_image(doc, target, str(params["tag"]))]
    if mode == "requests":
        return [_plan_requests(doc, target, params)]
    if mode == "paused":
        return [_plan_paused(doc, target, str(params["cpu_request"]))]
    raise PlanError(f"unknown mode {mode!r}")


def _plan_image(doc: dict[str, Any], target: Target, tag: str) -> Change:
    current = container(doc, target.container)["image"]
    repo, old_tag = split_image(current)
    if old_tag == tag and "@" not in current:
        raise PlanError(f"{target.ref} already uses tag {tag}")
    ops = set_path(doc, container_path(doc, target.container, "image"), f"{repo}:{tag}")
    return Change(
        target=target,
        ops=tuple(ops),
        change_kind="image_bump",
        context={"svc": target.name, "tag": tag},
    )


def _plan_requests(doc: dict[str, Any], target: Target, params: dict[str, Any]) -> Change:
    ops: list[Op] = []
    work = doc
    parts = []
    for resource in ("cpu", "memory"):
        if resource not in params:
            continue
        value = str(params[resource])
        step = resource_ops(work, target.container, resource, request=value)
        ops += step
        work = applied(work, step)
        parts.append(f"{resource} {value}")
    if not ops:
        raise PlanError(f"{target.ref} already has these requests")
    return Change(
        target=target,
        ops=tuple(ops),
        change_kind="requests_up",
        context={"svc": target.name, "value": ", ".join(parts)},
    )


def _plan_paused(doc: dict[str, Any], target: Target, cpu_request: str) -> Change:
    # Pausing alone changes nothing visible; the template change is what then never rolls out.
    pause_ops = set_path(doc, pointer("spec", "paused"), True)
    request_ops = resource_ops(
        applied(doc, pause_ops), target.container, "cpu", request=cpu_request
    )
    if not request_ops:
        raise PlanError(f"{target.ref} cpu request is already {cpu_request}; template unchanged")
    return Change(
        target=target,
        ops=tuple(pause_ops + request_ops),
        change_kind="pause_rollout",
        context={"svc": target.name, "value": cpu_request},
    )
