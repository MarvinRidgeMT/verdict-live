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

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from agent.runlog import RunLogger
from agent.stop_rules.reasons import RULE_OF, Reason
from agent.types import ApplyResult
from verdict_common.runlog import utc_now_iso

STATE_FILE = "write_guard.json"
LOCK_FILE = ".write_guard.lock"
INVESTIGATING, AWAITING, RESOLVED = "investigating", "awaiting_verify", "resolved"
# Accepted receipts that prove nothing landed. Anything else with ran=True (killed, no
# receipt, an untrusted receipt) leaves the cluster state unknown: keep the incident blocked.
RELEASING = frozenset({"rejected", "apply_failed"})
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


@contextmanager
def _locked(incident_dir: Path):
    incident_dir.mkdir(parents=True, exist_ok=True)
    with open(incident_dir / LOCK_FILE, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _write(incident_dir: Path, incident_id: str, state: str, commit: str | None = None) -> None:
    path = incident_dir / STATE_FILE
    tmp = path.with_suffix(".tmp")
    doc = {"incident_id": incident_id, "state": state, "updated": utc_now_iso(), "commit": commit}
    tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def claim_write(incident_dir: Path, incident_id: str, log: RunLogger, tier: str) -> Reason | None:
    """Atomically check and claim the incident's one write. None = claimed, go ahead.

    The claim (`awaiting_verify`) is written before apply, so a crash after the commit lands,
    or a second run racing this one, is refused until `record_apply` settles the state.
    """
    with _locked(incident_dir):
        state = _state(incident_dir, incident_id)
        if state == INVESTIGATING:
            _write(incident_dir, incident_id, AWAITING)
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
    """Settle the claim: nothing ran, or a trusted receipt says nothing landed -> released;
    verified -> resolved; reverted after a failed verify -> a new cycle; anything else
    (killed, no receipt, untrusted receipt, no verify result) stays awaiting_verify."""
    trusted_no_change = applied.ran and not applied.applied and applied.outcome in RELEASING
    if (not applied.ran and not applied.extra.get("state_unknown")) or trusted_no_change:
        state = INVESTIGATING
    elif applied.verified:
        state = RESOLVED
    elif applied.verify_pass is False and applied.outcome == "reverted":
        state = INVESTIGATING
    else:
        state = AWAITING
    with _locked(incident_dir):
        _write(incident_dir, incident_id, state, applied.commit)
