"""Tier 0 playbooks: known failures fixed by code, zero frontier tokens (S1).

`run(decision, incident, evidence, *, config, run_log, repo_root) -> Tier0Result` is what the
pipeline calls; see agent/tier0/runner.py and docs/plans/anish-tier0.md.
"""

from agent.tier0.runner import run

__all__ = ["run"]
