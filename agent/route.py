"""Which tier handles the incident. STUB (S0): always Tier 1. S1 owns the real router.

Interface (docs/agent/spec.md): rules first, then incident memory, then the Decide /
fault-cause classifier facts (`class.decide`, `class.fault_cause`) against
`routing.tier0_min_class_score`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent.runlog import RunLogger
from agent.types import RouteDecision


def route(
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    config: Mapping[str, Any],
    sie_on: bool,
    run_log: RunLogger,
    memory: Any = None,
) -> RouteDecision:
    threshold = float(config["routing"]["tier0_min_class_score"])
    eid = run_log.log(
        component="route",
        tier="0",
        ok=True,
        tool="route.stub",
        args={"sie": sie_on},
        result_summary="tier 1: routing not built yet (S1), every incident goes to Tier 1",
    )
    return RouteDecision(
        tier="1",
        rule="stub_no_router",
        threshold=threshold,
        evidence_ids=(eid,),
        reasons=("router stub (S0)",),
    )
