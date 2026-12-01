"""Verdict Live fault suite: realistic, leak-free fault injection for Online Boutique.

Public API for the eval runner (P5) and the history collector (P6):

    rec = faults.inject("oom-cart-fast")        # -> InjectionRecord (rec.run_id is opaque)
    faults.clear(rec.run_id)                    # back to the clean baseline, healthy
    gt = faults.resolved_ground_truth(rec.run_id)

Never pass anything from an InjectionRecord except `run_id` to the system under test.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

from faults.catalog import load_catalog
from faults.engine import InjectionError, clear, inject
from faults.model import GroundTruth
from faults.records import InjectionRecord, active, load

__all__ = [
    "InjectionError",
    "InjectionRecord",
    "active_runs",
    "clear",
    "inject",
    "resolved_ground_truth",
]


def active_runs(runs_dir: Path | None = None) -> list[InjectionRecord]:
    return active(runs_dir)


def _resolve(value: Any, chosen: list[str], fault_commits: list[str]) -> Any:
    if isinstance(value, str):
        if value == "$chosen":
            return chosen[0] if chosen else value
        if "$chosen_name" in value and chosen:
            return value.replace("$chosen_name", chosen[0].rsplit("/", 1)[-1])
        if value.startswith("$chosen:"):
            return chosen[int(value.split(":", 1)[1])]
        if value == "$fault_commit":
            return fault_commits[-1] if fault_commits else value
        return value
    if isinstance(value, list):
        return [_resolve(v, chosen, fault_commits) for v in value]
    if isinstance(value, dict):
        return {k: _resolve(v, chosen, fault_commits) for k, v in value.items()}
    return value


def resolved_ground_truth(run_id: str, runs_dir: Path | None = None) -> GroundTruth:
    """Ground truth with `$chosen`, `$chosen:N` and `$fault_commit` filled in from the run."""
    rec = load(run_id, runs_dir)
    gt = load_catalog().ground_truth[rec.variant_id]
    chosen = [f"{t['kind']}/{t['namespace']}/{t['name']}" for t in rec.chosen_targets]
    raw = json.loads(json.dumps(gt.raw))
    resolved = _resolve(raw, chosen, rec.fault_commits())
    from faults.model import parse_ground_truth

    out = parse_ground_truth(resolved, f"run {run_id}")
    return dataclasses.replace(out, raw=resolved)
