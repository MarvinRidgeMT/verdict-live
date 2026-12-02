"""Alert -> incident grouping and the incident lifecycle (settling -> frozen).

``assign(alert) -> incident_id`` is the swap point for smarter grouping (Abhinav's SIE
embedding grouping): implement ``GroupingStrategy`` and call ``set_strategy``. The default
strategy groups alerts by Alertmanager ``groupKey`` while the incident is settling or was frozen
less than ``update_window_s`` ago.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from mcp_read.sanitize import scrub_group_key, scrub_map
from mcp_read.timeutil import iso, now_utc, parse_ts
from verdict_common.ids import is_valid_id, new_id

log = logging.getLogger("incident")

SETTLING, BUILDING, BUILT, INVALID, FAILED = "settling", "building", "built", "invalid", "failed"
READY = "ready"  # frozen at its settle deadline, waiting for a free build slot
RETENTION = timedelta(hours=6)


SEVERITIES = ("info", "warning", "critical", "none")  # contracts/incident.schema.json
_FINGERPRINT = re.compile(r"^[0-9a-f]{16}$")


def _fingerprint(raw_fp: Any, labels: dict[str, str]) -> str:
    """Alertmanager's 16-hex fingerprint, or a stable hash of the labels (and whatever
    fingerprint was sent) so the contract's pattern always holds."""
    if isinstance(raw_fp, str) and _FINGERPRINT.match(raw_fp):
        return raw_fp
    blob = json.dumps({"labels": labels, "fingerprint": raw_fp}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def instance_key(alert: dict[str, Any]) -> str:
    """One alert instance: same fingerprint and same startsAt."""
    return f"{alert['fingerprint']}@{alert['starts_at']}"


def normalize_alert(raw: dict[str, Any]) -> dict[str, Any]:
    """Alertmanager webhook v4 alert -> incident.json alert. The raw severity label stays in
    ``labels``; ``severity`` is mapped onto the contract's enum (unknown -> "none")."""
    labels = scrub_map({str(k): str(v) for k, v in (raw.get("labels") or {}).items()})
    annotations = scrub_map({str(k): str(v) for k, v in (raw.get("annotations") or {}).items()})
    status = "resolved" if raw.get("status") == "resolved" else "firing"
    starts = parse_ts(raw.get("startsAt")) or now_utc()
    ends = parse_ts(raw.get("endsAt")) if status == "resolved" else None
    return {
        "name": labels.get("alertname", "unknown"),
        "severity": sev if (sev := labels.get("severity", "").lower()) in SEVERITIES else "none",
        "status": status,
        "starts_at": iso(starts),
        "ends_at": iso(ends),
        "labels": labels,
        "annotations": annotations,
        "fingerprint": _fingerprint(raw.get("fingerprint"), labels),
    }


@dataclass
class IncidentState:
    incident_id: str
    group_key: str
    first_seen: datetime
    settle_deadline: datetime
    # instance key (fingerprint@startsAt) -> alert; a re-fire of the same fingerprint is a new
    # instance and never overwrites the frozen one.
    alerts: dict[str, dict[str, Any]] = field(default_factory=dict)
    status: str = SETTLING
    frozen_at: datetime | None = None
    path: str | None = None
    error: str | None = None
    last_seen: datetime | None = None
    snapshot: list[dict[str, Any]] = field(default_factory=list)  # alerts at freeze time

    def view(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "group_key": self.group_key,
            "status": self.status,
            "first_seen": iso(self.first_seen),
            "frozen_at": iso(self.frozen_at),
            "path": self.path,
            "error": self.error,
            "alerts": [
                {
                    "name": a["name"],
                    "status": a["status"],
                    "fingerprint": a["fingerprint"],
                    "starts_at": a["starts_at"],
                    "update": bool(a.get("update")),
                }
                for a in self.alerts.values()
            ],
        }


class Registry:
    """Read-mostly view of recent incidents, handed to grouping strategies."""

    def __init__(self) -> None:
        self._items: dict[str, IncidentState] = {}

    def get(self, incident_id: str) -> IncidentState | None:
        return self._items.get(incident_id)

    def add(self, state: IncidentState) -> None:
        self._items[state.incident_id] = state

    def recent(self) -> list[IncidentState]:
        return sorted(self._items.values(), key=lambda s: s.first_seen, reverse=True)

    def prune(self, now: datetime) -> None:
        """Forget incidents with no activity for RETENTION (re-sends of a long-running alert
        count as activity, so they never open a duplicate incident)."""
        stale = [
            i for i, s in self._items.items() if now - (s.last_seen or s.first_seen) > RETENTION
        ]
        for iid in stale:
            del self._items[iid]


class GroupingStrategy(Protocol):
    def assign(self, alert: dict[str, Any], registry: Registry, now: datetime) -> str:
        """Return an existing incident id, or a fresh ``new_id('inc')`` for a new incident."""
        ...


@dataclass
class GroupKeyStrategy:
    update_window_s: float = 600

    def assign(self, alert: dict[str, Any], registry: Registry, now: datetime) -> str:
        # A re-sent notification for an alert we already hold belongs to the same incident.
        for state in registry.recent():
            if instance_key(alert) in state.alerts:
                return state.incident_id
        window = timedelta(seconds=self.update_window_s)
        for state in registry.recent():
            if state.group_key != alert.get("group_key"):
                continue
            if state.status == SETTLING or (state.frozen_at and now - state.frozen_at <= window):
                return state.incident_id
        return new_id("inc")


_strategy: GroupingStrategy = GroupKeyStrategy()
_default_registry = Registry()


def set_strategy(strategy: GroupingStrategy) -> None:
    global _strategy
    _strategy = strategy


def get_strategy() -> GroupingStrategy:
    return _strategy


def assign(
    alert: dict[str, Any], registry: Registry | None = None, now: datetime | None = None
) -> str:
    """The grouping hook: map one normalized alert (with ``group_key``) to an incident id.

    Whatever the strategy, the answer must be an opaque ``inc-<12 hex>`` id: it becomes a
    folder name under runs/, so anything else is refused here."""
    iid = _strategy.assign(alert, registry or _default_registry, now or now_utc())
    if not (isinstance(iid, str) and iid.startswith("inc-") and is_valid_id(iid)):
        raise ValueError(f"grouping strategy returned an invalid incident id: {iid!r}")
    return iid


@dataclass
class Change:
    incident_id: str
    action: str  # created | merged | update | resolved | duplicate
    alert: dict[str, Any]


class IncidentTracker:
    """Thread-safe incident lifecycle: ingest alerts, report incidents whose settle window ended."""

    def __init__(self, settle_s: float = 30, registry: Registry | None = None) -> None:
        self.settle = timedelta(seconds=settle_s)
        self.registry = registry or Registry()
        self._lock = threading.Lock()

    def ingest(self, payload: dict[str, Any], now: datetime | None = None) -> list[Change]:
        now = now or now_utc()
        group_key = scrub_group_key(str(payload.get("groupKey") or ""))
        changes: list[Change] = []
        with self._lock:
            self.registry.prune(now)
            for raw in payload.get("alerts") or []:
                alert = normalize_alert(raw)
                changes.append(self._ingest_one(alert, group_key, now))
        return changes

    def _ingest_one(self, alert: dict[str, Any], group_key: str, now: datetime) -> Change:
        key = instance_key(alert)
        if alert["status"] == "resolved":
            owner = next((s for s in self.registry.recent() if key in s.alerts), None)
            if owner is None:
                return Change("", "ignored", alert)
            owner.last_seen = now
            previous = owner.alerts[key]
            owner.alerts[key] = {**previous, "status": "resolved", "ends_at": alert["ends_at"]}
            if previous["status"] == "resolved":
                return Change(owner.incident_id, "duplicate", alert)
            return Change(
                owner.incident_id, "merged" if owner.status == SETTLING else "resolved", alert
            )
        try:
            iid = assign({**alert, "group_key": group_key}, self.registry, now)
        except ValueError:
            log.exception("grouping strategy failed for alert %s; ignoring it", alert["name"])
            return Change("", "ignored", alert)
        state = self.registry.get(iid)
        if state is None:
            state = IncidentState(iid, group_key, now, now + self.settle, last_seen=now)
            state.alerts[key] = alert
            self.registry.add(state)
            return Change(iid, "created", alert)
        state.last_seen = now
        # Same fingerprint and startsAt is the same alert instance: a re-send, or a stale firing
        # notification delivered after its resolve. Never flip a resolved alert back to firing.
        if key in state.alerts:
            return Change(iid, "merged" if state.status == SETTLING else "duplicate", alert)
        if state.status == SETTLING:
            state.alerts[key] = alert
            return Change(iid, "merged", alert)
        state.alerts[key] = {**alert, "update": True}
        return Change(iid, "update", alert)

    def due(self, now: datetime | None = None, limit: int | None = None) -> list[IncidentState]:
        """Freeze every incident whose settle window has ended (snapshot taken now, under the
        lock, so later alerts are updates), then hand out up to ``limit`` of the frozen ones
        for building, oldest first. The others wait as READY until a slot frees."""
        now = now or now_utc()
        picked: list[IncidentState] = []
        with self._lock:
            for state in self.registry.recent():
                if state.status == SETTLING and now >= state.settle_deadline:
                    state.status = READY
                    state.frozen_at = now
                    state.snapshot = [dict(a) for a in state.alerts.values()]
            waiting = sorted(
                (s for s in self.registry.recent() if s.status == READY),
                key=lambda s: s.settle_deadline,
            )
            for state in waiting[: len(waiting) if limit is None else max(0, limit)]:
                state.status = BUILDING
                picked.append(state)
        return picked

    def requeue(self, state: IncidentState) -> None:
        """Put an incident whose build couldn't be submitted back in the READY queue."""
        with self._lock:
            if state.status == BUILDING:
                state.status = READY

    def snapshot_alerts(self, state: IncidentState) -> list[dict[str, Any]]:
        """Alerts captured at freeze time (later updates are not in incident.json)."""
        with self._lock:
            return [dict(a) for a in state.snapshot]

    def mark(
        self, state: IncidentState, status: str, path: str | None = None, error: str | None = None
    ) -> None:
        with self._lock:
            state.status = status
            state.path = path
            state.error = error

    def views(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.view() for s in self.registry.recent()]
