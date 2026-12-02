"""Slow service: requests take much longer while every pod looks healthy.

Two mechanisms, both real-world:

  extra_latency  Online Boutique's productcatalogservice reads EXTRA_LATENCY (a Go duration such
                 as "400ms") at startup and sleeps that long in every ListProducts, GetProduct and
                 SearchProducts call. No other service reads it, so only that target is allowed.
                 Changing the env var changes the pod template, which rolls the pod by itself.
  cpu_limit      A CPU limit far below what the service uses under load. CFS throttling then
                 freezes the process for most of each 100ms period (the Omio story in k8s.af), so
                 its callers' p95 goes up. The request is lowered with the limit so the API server
                 accepts it. Very low limits can also slow probes enough to mark a pod NotReady.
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
    env_index,
    need_doc,
    resource_ops,
)
from faults.model import Component, Target
from faults.ops import Op, parse_quantity, set_path

LABELS = ("injected_latency", "cpu_limit_too_low")

MODES = ("extra_latency", "cpu_limit")
DELAY_ENV = "EXTRA_LATENCY"
# Only productcatalogservice reads EXTRA_LATENCY (productcatalogservice/server.go, v0.10.7).
DELAY_SERVICES = ("productcatalogservice",)

# Go time.ParseDuration syntax, one or more <number><unit> pairs ("400ms", "1s", "1m30s").
_GO_DURATION = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?(?:ns|us|µs|ms|s|m|h))+$")
_GO_UNIT_S = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}
_GO_PART = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ns|us|µs|ms|s|m|h)")
_BINARY_SUFFIXES = ("Ki", "Mi", "Gi", "Ti")

# Commit messages per change kind. {svc} is the Deployment name, {value} the new value.
MESSAGES = {
    "delay_env": (
        "enable request delay on {svc} to reproduce timeout bug",
        "slow {svc} responses for client retry check",
        "add {value} response delay to {svc} to repro frontend deadline issue",
        "set EXTRA_LATENCY={value} on {svc} while tuning client deadlines",
        "turn on artificial delay in {svc} to check checkout retries",
    ),
    "cpu_down": (
        "reduce cpu limits for cost savings",
        "cap {svc} cpu to stop noisy neighbour",
        "right-size {svc} cpu",
        "lower {svc} cpu limit to {value} after usage review",
        "trim {svc} cpu allocation to fit node budget",
    ),
}


def cause_label(params: dict[str, Any]) -> str:
    return "injected_latency" if params.get("mode") == "extra_latency" else "cpu_limit_too_low"


def go_duration_seconds(value: str) -> float:
    """Seconds in a Go duration string; ValueError if Go's time.ParseDuration would reject it."""
    text = str(value).strip()
    if not _GO_DURATION.match(text):
        raise ValueError(f"not a Go duration: {value!r}")
    return sum(float(n) * _GO_UNIT_S[u] for n, u in _GO_PART.findall(text))


def _check_delay(params: dict[str, Any], targets: tuple[Target, ...], problems: list[str]) -> None:
    extra = set(params) - {"mode", "value"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    try:
        if go_duration_seconds(params["value"]) <= 0:
            problems.append("params.value must be a positive duration")
    except (KeyError, ValueError):
        problems.append(
            "params.value must be a Go duration such as '400ms' "
            "(an unparsable value crashes the service instead)"
        )
    bad = sorted({t.name for t in targets} - set(DELAY_SERVICES))
    if bad:
        problems.append(f"{DELAY_ENV} is only read by {list(DELAY_SERVICES)}; got {bad}")


def _check_cpu(params: dict[str, Any], problems: list[str]) -> None:
    extra = set(params) - {"mode", "cpu_limit"}
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    before = len(problems)
    check_quantity(params, "cpu_limit", problems)
    if len(problems) > before:
        return
    value = str(params["cpu_limit"])
    if value.endswith(_BINARY_SUFFIXES) or parse_quantity(value) <= 0:
        problems.append("params.cpu_limit must be a positive CPU quantity such as '30m'")


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    deployment_targets(targets, problems)
    mode = params.get("mode")
    if mode == "extra_latency":
        _check_delay(params, targets, problems)
    elif mode == "cpu_limit":
        _check_cpu(params, problems)
    else:
        problems.append(f"params.mode must be one of {MODES}")
    return problems


def delay_env_ops(doc: dict[str, Any], cname: str | None, value: str) -> list[Op]:
    """Ops that set EXTRA_LATENCY=value on the container, adding the variable if it is absent."""
    cont = container(doc, cname)
    idx = env_index(cont, DELAY_ENV)
    if idx is None:
        entry = {"name": DELAY_ENV, "value": value}
        if cont.get("env"):
            return [{"op": "add", "path": container_path(doc, cname, "env", "-"), "value": entry}]
        return set_path(doc, container_path(doc, cname, "env"), [entry])
    current = cont["env"][idx]
    if current.get("value") == value and "valueFrom" not in current:
        raise PlanError(f"{DELAY_ENV} is already {value!r}")
    if "valueFrom" in current:
        return [
            {
                "op": "replace",
                "path": container_path(doc, cname, "env", idx),
                "value": {"name": DELAY_ENV, "value": value},
            }
        ]
    return set_path(doc, container_path(doc, cname, "env", idx, "value"), value)


def cpu_limit_ops(doc: dict[str, Any], cname: str | None, value: str) -> list[Op]:
    """Ops that lower the CPU limit to `value` (and the request with it). Refuses to raise it."""
    limits = (container(doc, cname).get("resources") or {}).get("limits") or {}
    current = limits.get("cpu")
    if current is not None and parse_quantity(value) >= parse_quantity(current):
        raise PlanError(f"cpu limit {value} is not below the current {current}")
    return resource_ops(doc, cname, "cpu", limit=value)


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    doc = need_doc(getdoc, target)
    params = component.params
    if params.get("mode") == "extra_latency":
        value = str(params["value"])
        ops = delay_env_ops(doc, target.container, value)
        kind = "delay_env"
    elif params.get("mode") == "cpu_limit":
        value = str(params["cpu_limit"])
        ops = cpu_limit_ops(doc, target.container, value)
        kind = "cpu_down"
    else:
        raise PlanError(f"unknown mode {params.get('mode')!r}")
    return [
        Change(
            target=target,
            ops=tuple(ops),
            change_kind=kind,
            context={"svc": target.name, "value": value},
        )
    ]
