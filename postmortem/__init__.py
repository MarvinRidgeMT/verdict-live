"""Incident report: one cited postmortem with a merged timeline (S4, extends ADD-08).

    make report RUN=<run_id>        # python -m postmortem --run <run_id>

writes `runs/<incident_id>/report.md` and `report.json` (contracts/report.schema.json).
"""

from __future__ import annotations


def link_for(incident_id: str) -> str:
    """Repo-relative path of an incident's report, for the approval page to link to."""
    return f"runs/{incident_id}/report.md"
