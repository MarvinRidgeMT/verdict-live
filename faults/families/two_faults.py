"""Two simultaneous faults: two components from different families on different services,
injected within a minute of each other (`stagger_s`).

There is no mechanism of its own: each component is planned by its own family module, and the
ground truth lists both causes. The right answer is a two-cause set or asking a human; confidently
fixing one cause leaves the incident open.
"""

from __future__ import annotations

from typing import Any

from faults.families._common import Change, GetDoc, PlanError
from faults.model import Component, Target

LABELS: tuple[str, ...] = ()
MESSAGES: dict[str, tuple[str, ...]] = {}


def cause_label(params: dict[str, Any]) -> str:
    raise PlanError("two_faults components are labelled by their own families")


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    return ["two_faults has no params of its own; put them on each component"] if params else []


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    raise PlanError("two_faults components are planned by their own families")
