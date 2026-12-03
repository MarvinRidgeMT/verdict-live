"""Offline stand-in for ``mcp_read.kube.KubeReader``, backed by an indexed ITBench snapshot.

The snapshots' k8sobjectsreceiver pulled every object in rounds (every 5 minutes in the ones
checked). An object is *current* if it appears in the last round at or before the snapshot's
end; one that dropped out earlier was deleted (e.g. a pod replaced in a rollout), so reads of it
fail the way the API server would, with a "last seen" hint.

Differences from the live reader, by necessity:
- pod logs come from OpenTelemetry log records, not the container runtime: each line is
  ``<time> <severity> <body>``, all containers of the pod are mixed, and there are no logs from
  a previous (crashed) instance.
- Secrets are refused outright (verdict-read refuses them too).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from mcp_read.timeutil import iso
from verdict_eval.itbench.snapshot import Snapshot

ROUND_SLACK_S = 90.0  # rows within this of a round's newest row belong to that round


def _iso(ts: float) -> str:
    return iso(datetime.fromtimestamp(ts, UTC))


class SnapshotKube:
    def __init__(self, snap: Snapshot) -> None:
        self.snap = snap
        self._until = snap.end.timestamp() + ROUND_SLACK_S

    def _rows(self, kind: str, namespace: str | None, name: str | None = None) -> list[Any]:
        if kind == "Secret":
            raise PermissionError("Secrets are not available through verdict-read.")
        sql = "SELECT namespace, name, ts, body FROM objects WHERE kind = ? AND ts <= ?"
        params: list[Any] = [kind, self._until]
        if namespace is not None:
            sql += " AND namespace = ?"
            params.append(namespace)
        if name is not None:
            sql += " AND name = ?"
            params.append(name)
        return self.snap.query(sql + " ORDER BY ts", tuple(params))

    def _newest_round(self) -> float | None:
        """The newest pull round at or before "now", over every kind: each round pulls all
        objects at one instant (spread 0 s in all 40 public snapshots), so an object missing
        from it was deleted, even when every object of its kind went."""
        if not hasattr(self, "_newest"):
            row = self.snap.query("SELECT max(ts) AS t FROM objects WHERE ts <= ?", (self._until,))
            self._newest = row[0]["t"]
        return self._newest

    def list_objects(self, kind: str, namespace: str | None) -> list[dict[str, Any]]:
        self.snap.require_frozen_clock()  # pod ages and event windows are relative to "now"
        if kind == "Event":
            return self._events(namespace)
        latest: dict[tuple[str, str], Any] = {}
        for row in self._rows(kind, namespace):
            latest[(row["namespace"], row["name"])] = row
        newest = self._newest_round()
        if newest is None:
            return []
        return [
            json.loads(r["body"])
            for _, r in sorted(latest.items())
            if r["ts"] >= newest - ROUND_SLACK_S
        ]

    def get_object(self, kind: str, name: str, namespace: str | None) -> dict[str, Any]:
        rows = self._rows(kind, namespace, name)
        where = f" in namespace {namespace}" if namespace else ""
        if not rows:
            raise LookupError(f"{kind} {name!r} not found{where}")
        last = rows[-1]
        newest = self._newest_round()
        if newest is not None and last["ts"] < newest - ROUND_SLACK_S:
            raise LookupError(
                f"{kind} {name!r} not found{where} (deleted; last seen {_iso(last['ts'])})"
            )
        return json.loads(last["body"])

    def _events(self, namespace: str | None) -> list[dict[str, Any]]:
        """Each Event once, as its newest version at or before "now". The events files are watch
        streams (ADDED, MODIFIED with a bumped count, DELETED); summing the records would inflate
        every count. Deletions come in bursts: clean-up before the incident window (honored, the
        Event is gone) and teardown at the end of capture (ignored: in Scenario-3 it deletes
        every Event seconds before the capture ends, which would hide the incident's own)."""
        sql = "SELECT * FROM events WHERE ts <= ?"
        params: tuple[Any, ...] = (self.snap.end.timestamp(),)
        if namespace is not None:
            sql += " AND namespace = ?"
            params = (*params, namespace)
        window_start = self.snap.start.timestamp()
        latest: dict[Any, Any] = {}
        for r in self.snap.query(sql + " ORDER BY ts", params):
            if r["watch_type"] == "DELETED" and r["ts"] >= window_start:
                continue
            key = r["uid"] or (
                r["namespace"], r["object_kind"], r["object_name"], r["reason"], r["type"],
                r["source"], r["message"],
            )  # fmt: skip
            latest.pop(key, None)  # re-insert so the order follows the newest version
            latest[key] = r
        current = [r for r in latest.values() if r["watch_type"] != "DELETED"]
        return [
            {
                "type": r["type"],
                "reason": r["reason"],
                "message": r["message"],
                "count": r["count"] or 1,
                "involvedObject": {
                    "kind": r["object_kind"],
                    "name": r["object_name"],
                    "namespace": r["namespace"],
                },
                "firstTimestamp": r["first_ts"] or None,
                "lastTimestamp": r["last_ts"] or _iso(r["ts"]),
                "source": {"component": r["source"]},
            }
            for r in current
        ]

    def log_note(self, namespace: str, pod: str) -> str | None:
        """For verdict-read's ``get_logs`` (``Backends.extra["log_note"]``): its header names
        one container, but OTel log records don't say which container wrote them."""
        if self._container_count(namespace, pod) <= 1:
            return None
        return (
            "(offline snapshot: these are the lines of all containers of this pod; "
            "the snapshot does not record which container wrote each line)"
        )

    def _container_count(self, namespace: str, pod: str) -> int:
        try:
            return len(
                (self.get_object("Pod", pod, namespace).get("spec") or {}).get("containers") or []
            )
        except LookupError:
            return 0

    def pod_logs(
        self,
        namespace: str,
        pod: str,
        container: str | None,
        since_s: int | None,
        tail: int | None,
        previous: bool,
        limit_bytes: int,
    ) -> str:
        if previous:
            raise RuntimeError(
                "previous-instance logs are not in this offline snapshot; read the current logs"
            )
        end = self.snap.end.timestamp()
        start = end - since_s if since_s else float("-inf")
        limit = int(tail) if tail is not None else -1  # SQLite: LIMIT -1 means no limit
        rows = self.snap.query(
            "SELECT ts, severity, body FROM logs WHERE namespace = ? AND pod = ? "
            "AND ts > ? AND ts <= ? ORDER BY ts DESC LIMIT ?",
            (namespace, pod, start, end, limit),
        )[::-1]
        text = "\n".join(f"{_iso(r['ts'])} {r['severity'] or '-'} {r['body']}" for r in rows)
        data = text.encode()
        if len(data) > limit_bytes:
            text = data[-limit_bytes:].decode("utf-8", errors="ignore")
        return text
