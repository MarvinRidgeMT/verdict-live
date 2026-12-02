"""Tier 0 playbooks: known failures fixed by code, zero frontier tokens. STUB (S0): no
playbooks yet, so every incident steps down to Tier 1. S1 owns the real playbooks."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent.runlog import RunLogger
from agent.types import RouteDecision, Tier0Result


def run(
    decision: RouteDecision,
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    config: Mapping[str, Any],
    run_log: RunLogger,
    repo_root: Path,
) -> Tier0Result:
    eid = run_log.log(
        component="tier0",
        tier="0",
        ok=True,
        tool="tier0.stub",
        result_summary="step down: no playbook (Tier 0 not built yet, S1)",
    )
    return Tier0Result(status="step_down", step_down_reason="no playbook", evidence_ids=(eid,))
