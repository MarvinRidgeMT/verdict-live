"""Per-incident write guard across agent runs (ADD-07 rules 2 and 4, persisted).

One pipeline run applies at most one change and waits for its verify. This guard covers the
next run on the same incident: the state lives in the incident's folder (`runs/<incident_id>/`).

- verify passed (apply-and-check `verified`)      -> `resolved`: every later write is refused
  with `incident_resolved` (freeze after success);
- a change landed but no verify result came back -> `awaiting_verify`: refused with
  `one_change_per_verify_cycle` until a human looks;
- verify failed and the change was reverted      -> a new cycle may start.

An unreadable state file, or one for another incident, refuses the write (fail closed).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent.runlog import RunLogger
from agent.stop_rules.reasons import RULE_OF, Reason
from agent.types import ApplyResult
from verdict_common.runlog import utc_now_iso

STATE_FILE = "write_guard.json"
INVESTIGATING, AWAITING, RESOLVED = "investigating", "awaiting_verify", "resolved"
REFUSAL = {RESOLVED: Reason.INCIDENT_RESOLVED, AWAITING: Reason.ONE_CHANGE_PER_VERIFY_CYCLE}


def _state(incident_dir: Path, incident_id: str) -> str | None:
    path = incident_dir / STATE_FILE
    if not path.exists():
        return INVESTIGATING
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("incident_id") != incident_id:
        return None
    state = doc.get("state")
    return state if state in (INVESTIGATING, AWAITING, RESOLVED) else None


def check_write(incident_dir: Path, incident_id: str, log: RunLogger, tier: str) -> Reason | None:
    """None if a write may go ahead; otherwise the logged refusal reason."""
    state = _state(incident_dir, incident_id)
    if state == INVESTIGATING:
        return None
    reason = REFUSAL.get(state or "", Reason.ONE_CHANGE_PER_VERIFY_CYCLE)
    log.log(
        component="gate",
        tier=tier,
        ok=False,
        tool="incident_write_guard",
        args={"state": state},
        result_summary=f"refused write: {reason.value} (incident state {state or 'unreadable'})",
        extra={"reason": reason.value, "rule": RULE_OF[reason]},
    )
    return reason


def record_apply(incident_dir: Path, incident_id: str, applied: ApplyResult) -> None:
    if not applied.ran or not applied.applied:
        return
    if applied.verified:
        state = RESOLVED
    elif applied.verify_pass is False and applied.outcome == "reverted":
        state = INVESTIGATING
    else:
        state = AWAITING
    path = incident_dir / STATE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "incident_id": incident_id,
                "state": state,
                "updated": utc_now_iso(),
                "commit": applied.commit,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)
