"""Offline stand-ins for ``mcp_read.jaeger.JaegerClient`` and ``mcp_read.gitread.GitReader``.

Traces are rebuilt from the snapshot's span rows in Jaeger's legacy JSON shape (``traceID``,
``spans[spanID, operationName, references, startTime µs, duration µs, tags, processID]``,
``processes``) so verdict-read's ``trace_summary`` and ``span_tree`` read them unchanged. Only
spans at or before the snapshot's end are visible. ITBench snapshots carry no GitOps history,
so every Git read fails with a plain message.
"""

from __future__ import annotations

from typing import Any

from mcp_read.jaeger import _TRACE_ID_RE
from verdict_eval.itbench.snapshot import Snapshot

ERROR_CODES = ("Error", "STATUS_CODE_ERROR", "2")
_ERR = ", ".join("?" * len(ERROR_CODES))


class SnapshotJaeger:
    def __init__(self, snap: Snapshot) -> None:
        self.snap = snap
        self._end = snap.end.timestamp()

    def services(self) -> list[str]:
        rows = self.snap.query(
            "SELECT DISTINCT service_name FROM spans WHERE service_name != '' AND ts <= ?",
            (self._end,),
        )
        return sorted(r["service_name"] for r in rows)

    def search(
        self, service: str, start_s: float, end_s: float, limit: int, errors_only: bool = False
    ) -> list[dict[str, Any]]:
        """Up to ``limit`` traces with a ``service`` span starting in [start_s, end_s], newest
        first; ``errors_only`` keeps traces holding at least one error span."""
        self.snap.require_frozen_clock()  # the tool asks for "the last N minutes"
        end_s = min(end_s, self._end)
        sql = (
            "SELECT trace_id, max(ts) AS last FROM spans WHERE service_name = ? "
            "AND ts >= ? AND ts <= ?"
        )
        params: tuple[Any, ...] = (service, start_s, end_s)
        if errors_only:
            sql += (
                f" AND trace_id IN (SELECT trace_id FROM spans WHERE status_code IN ({_ERR}) "
                "AND ts <= ?)"
            )
            params = (*params, *ERROR_CODES, self._end)
        sql += " GROUP BY trace_id ORDER BY last DESC LIMIT ?"
        ids = [r["trace_id"] for r in self.snap.query(sql, (*params, max(1, int(limit))))]
        if not ids:
            return []
        marks = ", ".join("?" * len(ids))
        rows = self.snap.query(
            f"SELECT * FROM spans WHERE trace_id IN ({marks}) AND ts <= ? ORDER BY ts",
            (*ids, self._end),
        )  # one query for every selected trace, not one per trace
        by_trace: dict[str, list[Any]] = {i: [] for i in ids}
        for r in rows:
            by_trace[r["trace_id"]].append(r)
        return [self._build(i, by_trace[i]) for i in ids if by_trace[i]]

    def trace(self, trace_id: str) -> dict[str, Any]:
        if not _TRACE_ID_RE.match(trace_id or ""):
            raise ValueError(f"invalid trace id: {trace_id!r}")
        rows = self.snap.query(
            "SELECT * FROM spans WHERE trace_id = ? AND ts <= ? ORDER BY ts",
            (trace_id, self._end),
        )
        if not rows:
            raise LookupError("not found")
        return self._build(trace_id, rows)

    @staticmethod
    def _build(trace_id: str, rows: list[Any]) -> dict[str, Any]:
        """Span rows (oldest first) -> one trace in Jaeger's legacy JSON shape."""
        processes: dict[str, dict[str, str]] = {}
        pid_of: dict[str, str] = {}
        spans = []
        for r in rows:
            svc = r["service_name"] or "?"
            if svc not in pid_of:
                pid_of[svc] = f"p{len(pid_of) + 1}"
                processes[pid_of[svc]] = {"serviceName": svc}
            tags = [{"key": "span.kind", "value": (r["span_kind"] or "").lower()}]
            if r["status_code"] in ERROR_CODES:
                tags.append({"key": "otel.status_code", "value": "ERROR"})
                tags.append({"key": "error", "value": True})
            if r["status_message"]:
                tags.append({"key": "otel.status_description", "value": r["status_message"]})
            if r["pod"]:
                tags.append({"key": "k8s.pod.name", "value": r["pod"]})
            refs = (
                [{"refType": "CHILD_OF", "traceID": trace_id, "spanID": r["parent_span_id"]}]
                if r["parent_span_id"]
                else []
            )
            spans.append(
                {
                    "traceID": trace_id,
                    "spanID": r["span_id"],
                    "operationName": r["span_name"],
                    "references": refs,
                    "startTime": int(round(r["ts"] * 1e6)),
                    "duration": int((r["duration_ns"] or 0) // 1000),
                    "tags": tags,
                    "processID": pid_of[svc],
                }
            )
        return {"traceID": trace_id, "spans": spans, "processes": processes}

    def callers(self, service: str, end_s: float, lookback_s: float) -> list[str]:
        """Services whose spans are direct parents of ``service`` spans in the window."""
        self.snap.require_frozen_clock()
        end_s = min(end_s, self._end)
        rows = self.snap.query(
            "SELECT DISTINCT p.service_name AS caller FROM spans c JOIN spans p "
            "ON p.trace_id = c.trace_id AND p.span_id = c.parent_span_id "
            "WHERE c.service_name = ? AND c.ts > ? AND c.ts <= ? AND p.service_name != ?",
            (service, end_s - lookback_s, end_s, service),
        )
        return sorted(r["caller"] for r in rows if r["caller"])


class NoGit:
    """ITBench snapshots have no GitOps repository; every Git read says so."""

    # Agent-visible: says what is missing without naming the (public, memorable) benchmark.
    MESSAGE = "no GitOps history in this offline snapshot (no Git repository was captured)"

    def resolve_ref(self, *_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError(self.MESSAGE)

    def log(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError(self.MESSAGE)

    def show(self, *_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError(self.MESSAGE)

    def manifest_objects(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError(self.MESSAGE)
