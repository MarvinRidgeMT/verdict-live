"""Benign noise: alert-worthy signals with no user impact, where the right call is no_action.

This is a natural Online Boutique mechanism, not a fake noisy workload. The frontend calls
adservice with a 100 ms deadline and swallows any error: it logs WARN "failed to retrieve ads"
and renders the page without an ad. So when adservice is slow or restarting, there are client-side
DeadlineExceeded spans and WARN logs (and HighErrorRate, if the alert rule counts client spans),
while browse, cart and checkout are untouched.

Two modes:
  cpu_limit  lower adservice's CPU limit moderately. The JVM is throttled often enough to miss the
             100 ms ad deadline but stays alive and Ready. Looks exactly like ordinary cost tuning
             (same change kind as the CPU mode of the latency family, on purpose).
  restart    a routine restart (template annotation bump for commit, `kubectl rollout restart` for
             drift). JVM warm-up after the restart gives a burst of ad deadline misses.
"""

from __future__ import annotations

from typing import Any

from faults.families._common import (
    Change,
    GetDoc,
    PlanError,
    check_quantity,
    container,
    deployment_targets,
    need_doc,
    resource_ops,
)
from faults.model import Component, Target
from faults.ops import parse_quantity, set_path

LABELS = ("benign_noise",)

MODES = ("cpu_limit", "restart", "scale_to_zero")

# Ads are the one dependency the frontend treats as best-effort: errors are swallowed and the page
# renders without an ad. Every other dependency either fails the page (catalog, currency, cart,
# shipping, checkout, recommendations) or loses something the user wanted (a failing emailservice
# is only logged by checkout, but the customer never gets the order confirmation). So adservice is
# the only target whose degradation has no user impact.
ALLOWED_TARGETS = ("adservice",)

# A moderate CPU cut: low enough that the JVM often misses the 100 ms ad deadline, high enough
# that it still starts and passes its gRPC probes. Much lower and it would crash-loop, which is a
# real fault, not noise. The upper bound is the plan-time check that the limit actually goes down.
MIN_CPU_LIMIT = "100m"

# Commit messages for this change kind. {svc} is the Deployment name, {value} the new limit.
# Kept generic so they read like any other cost-tuning commit (the latency family shares the kind).
MESSAGES = {
    "cpu_down": (
        "right-size {svc} cpu",
        "reduce cpu limits for cost savings",
        "right-size {svc} cpu after utilization review",
        "lower {svc} cpu limit to {value}",
        "trim {svc} cpu headroom to fit node budget",
        "align {svc} cpu with capacity plan",
    ),
    # Ads switched off on purpose (budget, vendor pause). The Service then has no endpoints, every
    # ad call fails at once (no deadline wait, so no page gets slower) and the frontend renders
    # without ads: dependency alerts fire, users don't notice. A CPU cut can't do this: it only
    # slows the JVM's startup, steady-state ad calls stay well inside the 100 ms deadline.
    "scale_down": (
        "pause {svc} while the ad partner contract is on hold",
        "scale {svc} to zero to save cost over the holidays",
        "turn off {svc} until the new ad inventory is ready",
        "disable {svc} for the campaign freeze",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "benign_noise"


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    bad = sorted({t.name for t in targets} - set(ALLOWED_TARGETS))
    if bad:
        problems.append(
            f"only {list(ALLOWED_TARGETS)} may be targeted (callers swallow its errors); got {bad}"
        )
    mode = params.get("mode")
    if mode not in MODES:
        problems.append(f"params.mode must be one of {MODES}")
        return problems
    allowed = {"mode", "cpu_limit"} if mode == "cpu_limit" else {"mode"}
    extra = set(params) - allowed
    if extra:
        problems.append(f"unknown params {sorted(extra)} for mode {mode}")
    if mode == "cpu_limit":
        check_quantity(params, "cpu_limit", problems)
        if not problems and parse_quantity(params["cpu_limit"]) < parse_quantity(MIN_CPU_LIMIT):
            problems.append(
                f"params.cpu_limit below {MIN_CPU_LIMIT} would stop the JVM "
                "starting, which is a real fault, not noise"
            )
    return problems


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    if component.params["mode"] == "scale_to_zero":
        ops = set_path(doc, "/spec/replicas", 0)
        return [
            Change(
                target=target,
                ops=tuple(ops),
                change_kind="scale_down",
                context={"svc": target.name},
            )
        ]
    if component.params["mode"] == "restart":
        return [
            Change(
                target=target,
                ops=(),
                restart=target,
                change_kind="restart",
                context={"svc": target.name},
            )
        ]
    limit = str(component.params["cpu_limit"])
    current = ((container(doc, target.container).get("resources") or {}).get("limits") or {}).get(
        "cpu"
    )
    if current is None or parse_quantity(limit) >= parse_quantity(current):
        raise PlanError(
            f"{target.ref}: cpu_limit {limit} must be below the current limit {current}"
        )
    ops = resource_ops(doc, target.container, "cpu", limit=limit)
    return [
        Change(
            target=target,
            ops=tuple(ops),
            change_kind="cpu_down",
            context={"svc": target.name, "value": limit},
        )
    ]
