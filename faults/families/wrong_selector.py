"""Service selector mismatch: change a Service's selector so it matches no pods.

Two realistic ways this happens. `add` puts an extra key on the selector that the pods don't carry
(e.g. `version: v2` ahead of a canary rollout that never labelled the pods). `set` replaces the
selector outright (e.g. `app: payment-service` while renaming labels, but the pods still say
`app: paymentservice`). Either way the Service ends up with zero endpoints while every pod stays
Running and Ready: the pods look fine, the Service is what's broken, and callers get errors.
"""

from __future__ import annotations

import re
from typing import Any

from faults.families._common import Change, GetDoc, PlanError, need_doc
from faults.model import Component, Target
from faults.ops import Op, pointer, set_path

LABELS = ("service_selector_mismatch",)

MODES = ("add", "set")

# Commit messages for this change kind. {svc} is the Service name, {selector} the resulting
# selector written as `k=v,k=v`.
MESSAGES = {
    "selector_change": (
        "point {svc} service at {selector}",
        "align {svc} service selector with new label scheme",
        "prep {svc} service for canary rollout",
        "update {svc} service selector to {selector}",
        "tighten {svc} service selector",
    ),
}

# Kubernetes label syntax: optional DNS prefix, a name segment of up to 63 chars, values likewise.
_LABEL_NAME = r"[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?"
_LABEL_KEY = re.compile(rf"^([a-z0-9]([a-z0-9.-]{{0,251}}[a-z0-9])?/)?{_LABEL_NAME}$")
_LABEL_VALUE = re.compile(rf"^({_LABEL_NAME})?$")


def cause_label(params: dict[str, Any]) -> str:
    return "service_selector_mismatch"


def _check_selector(selector: Any, problems: list[str]) -> bool:
    if not isinstance(selector, dict) or not selector:
        problems.append("params.selector must be a non-empty mapping of label key to value")
        return False
    ok = True
    for key, value in selector.items():
        if not isinstance(key, str) or not _LABEL_KEY.match(key):
            problems.append(f"params.selector key {key!r} is not a valid label key")
            ok = False
        if not isinstance(value, str) or not value or not _LABEL_VALUE.match(value):
            problems.append(f"params.selector value {value!r} is not a valid label value")
            ok = False
    return ok


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    if any(t.kind != "Service" for t in targets):
        problems.append("targets must be Services")
    mode = params.get("mode")
    if mode not in MODES:
        problems.append(f"params.mode must be one of {MODES}")
    extra = set(params) - {"mode", "selector"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    if not _check_selector(params.get("selector"), problems):
        return problems
    selector = params["selector"]
    if mode == "add" and "app" in selector:
        problems.append("mode add must introduce a new key; use mode set to change 'app'")
    if mode == "set":
        for t in targets:
            # Online Boutique pods are labelled app=<name>: that selector would change nothing.
            if selector == {"app": t.name}:
                problems.append(f"selector {selector} still matches the {t.name} pods")
    return problems


def _resulting_selector(
    current: dict[str, str], mode: str, selector: dict[str, str]
) -> dict[str, str]:
    return {**current, **selector} if mode == "add" else dict(selector)


def _pod_labels(getdoc: GetDoc, target: Target) -> dict[str, str] | None:
    deployment = getdoc(Target("Deployment", target.namespace, target.name))
    if deployment is None:
        return None
    return ((deployment["spec"]["template"].get("metadata") or {}).get("labels")) or {}


def _ops(doc: dict[str, Any], mode: str, selector: dict[str, str]) -> list[Op]:
    if mode == "set":
        return set_path(doc, pointer("spec", "selector"), dict(selector))
    ops: list[Op] = []
    for key, value in selector.items():
        ops += set_path(doc, pointer("spec", "selector", key), value)
    return ops


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    mode = component.params["mode"]
    selector = {str(k): str(v) for k, v in component.params["selector"].items()}
    current = dict(doc.get("spec", {}).get("selector") or {})
    if not current:
        raise PlanError(f"{target.ref} has no selector")
    new = _resulting_selector(current, mode, selector)
    if new == current:
        raise PlanError(f"{target.ref} selector is already {current}")
    labels = _pod_labels(getdoc, target)
    if labels is not None and all(labels.get(k) == v for k, v in new.items()):
        raise PlanError(f"selector {new} still matches the {target.name} pods")
    rendered = ",".join(f"{k}={v}" for k, v in new.items())
    return [
        Change(
            target=target,
            ops=tuple(_ops(doc, mode, selector)),
            change_kind="selector_change",
            context={"svc": target.name, "selector": rendered},
        )
    ]
