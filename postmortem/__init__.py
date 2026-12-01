"""Postmortem and merged incident timeline (ADD-08).

    python -m postmortem --run-dir runs/<incident_id>

writes `runs/<incident_id>/postmortem.md` and `postmortem.json` (contracts/postmortem.schema.json).
"""

from __future__ import annotations


def link_for(incident_id: str) -> str:
    """Repo-relative path of an incident's postmortem, for the approval page to link to."""
    return f"runs/{incident_id}/postmortem.md"
