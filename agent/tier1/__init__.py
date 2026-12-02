"""Tier 1: Claude investigates hard cases; code turns its hypotheses into a conformal cause set.

The pipeline calls `run(incident, evidence, route_decision, *, config, run_log, llm, repo_root,
timeout_s, budget_usd) -> Tier1Result`. See agent/tier1/loop.py and docs/agent/tier1.md.
"""

from __future__ import annotations

from typing import Any


def run(*args: Any, **kwargs: Any) -> Any:
    from agent.tier1.loop import run as _run  # lazy: submodules import this package

    return _run(*args, **kwargs)
