"""Row normalizers: both ITBench snapshot formats -> one canonical row per table.

ITBench-AA revision 76df38a8 ships two formats (checked over all 40 public scenarios):
- "flat" (5 scenarios): snake_case columns such as ``object_kind``, ``k8s_pod_name``.
- "otel" (35 scenarios): the OpenTelemetry ClickHouse exporter's raw columns (``Timestamp``,
  ``Body``, ``ResourceAttributes`` as a Python dict literal ...). Kubernetes objects and events
  are k8sobjectsreceiver log records whose ``Body`` is the object, or a watch event
  ``{"type": ..., "object": ...}``. Events are ``events.k8s.io/v1`` or core ``v1``.
  Columns: https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/exporter/clickhouseexporter
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

Row = tuple[Any, ...]
Normalizer = Callable[[list[str]], Row | None]

COLUMNS = {
    "objects": ("ts", "kind", "namespace", "name", "body"),
    "events": ("ts", "namespace", "type", "reason", "message", "count", "object_kind",
               "object_name", "first_ts", "last_ts", "source", "watch_type", "uid"),
    "logs": ("ts", "service_name", "severity", "body", "namespace", "pod", "trace_id", "span_id"),
    "spans": ("ts", "trace_id", "span_id", "parent_span_id", "span_name", "span_kind",
              "service_name", "duration_ns", "status_code", "status_message", "pod"),
}  # fmt: skip


# Columns each format must have, per table; a file without them fails preparation.
REQUIRED = {
    "objects": {"flat": ("timestamp", "body", "object_kind", "object_name"),
                "otel": ("Timestamp", "Body")},
    "events": {"flat": ("timestamp", "reason", "message", "object_kind", "object_name"),
               "otel": ("Timestamp", "Body")},
    "logs": {"flat": ("timestamp", "body", "k8s_namespace", "k8s_pod_name"),
             "otel": ("Timestamp", "Body", "ResourceAttributes")},
    "spans": {"flat": ("timestamp", "trace_id", "span_id", "parent_span_id", "span_name",
                       "service_name", "duration", "status_code"),
              "otel": ("Timestamp", "TraceId", "SpanId", "ParentSpanId", "SpanName",
                       "ServiceName", "Duration", "StatusCode")},
}  # fmt: skip
# Canonical fields a row must not leave empty (else it is rejected and counted).
IDENTITY = {
    "objects": ("kind", "name"),
    "events": ("reason",),
    "logs": (),
    "spans": ("trace_id", "span_id"),
}


def missing_columns(table: str, header: list[str]) -> list[str]:
    fmt = "otel" if "Timestamp" in header else "flat"
    return [c for c in REQUIRED[table][fmt] if c not in header]


def has_identity(table: str, row: Row) -> bool:
    cols = COLUMNS[table]
    return all(row[cols.index(c)] not in (None, "") for c in IDENTITY[table])


def parse_ts(text: str | None) -> float | None:
    """``2026-03-12 21:29:18.963876394`` (UTC, nanoseconds) -> epoch seconds."""
    if not text:
        return None
    head, _, frac = text.strip().partition(".")
    try:
        dt = datetime.fromisoformat(head.replace("T", " ")).replace(tzinfo=UTC)
    except ValueError:
        return None
    return dt.timestamp() + (float("0." + frac) if frac.isdigit() else 0.0)


@lru_cache(maxsize=4096)
def pydict(text: str) -> dict[str, Any] | None:
    """A Python dict literal (``{'k8s.pod.name': 'x'}``) as written by the exporter; {} for an
    empty cell; None when the text is not a dict literal (the row is then rejected and counted,
    never silently stripped of its pod or labels)."""
    if not text:
        return {}
    if not text.startswith("{"):
        return None
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _int(text: Any) -> int | None:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _getter(header: list[str]) -> Callable[[list[str], str], str]:
    index = {h: i for i, h in enumerate(header)}

    def get(row: list[str], col: str) -> str:
        i = index.get(col)
        return row[i] if i is not None and i < len(row) else ""

    return get


def _is_otel(header: list[str]) -> bool:
    return "Timestamp" in header


def _map(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _decode(text: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """A k8sobjectsreceiver ``Body``: ``(record, object)``, unwrapping a watch event
    ``{"type", "object"}``; None for anything that isn't a JSON object of that shape."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if "kind" not in body and "object" in body:
        obj = body["object"]
        return (body, obj) if isinstance(obj, dict) else None
    return body, body


def objects(header: list[str]) -> Normalizer:
    get = _getter(header)
    if not _is_otel(header):
        return lambda r: (
            parse_ts(get(r, "timestamp")),
            get(r, "object_kind"),
            get(r, "namespace"),
            get(r, "object_name"),
            get(r, "body"),
        )

    def otel(r: list[str]) -> Row | None:
        decoded = _decode(get(r, "Body"))
        if decoded is None:
            return None
        obj = decoded[1]
        meta = _map(obj.get("metadata"))
        return (parse_ts(get(r, "Timestamp")), obj.get("kind", ""), meta.get("namespace", ""),
                meta.get("name", ""), json.dumps(obj))  # fmt: skip

    return otel


def events(header: list[str]) -> Normalizer:
    get = _getter(header)
    if not _is_otel(header):
        return lambda r: (
            parse_ts(get(r, "timestamp")), get(r, "object_namespace") or get(r, "namespace"),
            get(r, "event_kind"), get(r, "reason"), get(r, "message"),
            _int(get(r, "event_count")), get(r, "object_kind"), get(r, "object_name"),
            "", get(r, "event_time"), get(r, "source_component"), get(r, "event_type"), "",
        )  # fmt: skip

    def otel(r: list[str]) -> Row | None:
        decoded = _decode(get(r, "Body"))
        if decoded is None:
            return None
        body, ev = decoded
        meta = _map(ev.get("metadata"))
        watch = body.get("type", "") if ev is not body else ""
        about = _map(ev.get("regarding")) or _map(ev.get("involvedObject"))
        source = _map(ev.get("deprecatedSource")) or _map(ev.get("source"))
        series = _map(ev.get("series"))
        return (
            parse_ts(get(r, "Timestamp")),
            about.get("namespace") or meta.get("namespace", ""),
            ev.get("type", ""),
            ev.get("reason", ""),
            ev.get("note") or ev.get("message") or "",
            _int(series.get("count") or ev.get("deprecatedCount") or ev.get("count")),
            about.get("kind", ""),
            about.get("name", ""),
            ev.get("deprecatedFirstTimestamp") or ev.get("firstTimestamp") or "",
            series.get("lastObservedTime") or ev.get("deprecatedLastTimestamp")
            or ev.get("lastTimestamp") or ev.get("eventTime") or "",
            source.get("component") or ev.get("reportingController") or "",
            watch,
            meta.get("uid") or meta.get("name") or "",
        )  # fmt: skip

    return otel


def logs(header: list[str]) -> Normalizer:
    get = _getter(header)
    if not _is_otel(header):
        return lambda r: (
            parse_ts(get(r, "timestamp")), get(r, "service_name"), get(r, "severity_text"),
            get(r, "body"), get(r, "k8s_namespace"), get(r, "k8s_pod_name"),
            get(r, "trace_id"), get(r, "span_id"),
        )  # fmt: skip

    def otel(r: list[str]) -> Row | None:
        res = pydict(get(r, "ResourceAttributes"))
        if res is None:
            return None
        return (
            parse_ts(get(r, "Timestamp")), get(r, "ServiceName"), get(r, "SeverityText"),
            get(r, "Body"), res.get("k8s.namespace.name", ""), res.get("k8s.pod.name", ""),
            get(r, "TraceId"), get(r, "SpanId"),
        )  # fmt: skip

    return otel


def spans(header: list[str]) -> Normalizer:
    get = _getter(header)
    if not _is_otel(header):
        return lambda r: (
            parse_ts(get(r, "timestamp")), get(r, "trace_id"), get(r, "span_id"),
            get(r, "parent_span_id"), get(r, "span_name"), get(r, "span_kind"),
            get(r, "service_name"), _int(get(r, "duration")), get(r, "status_code"),
            get(r, "status_message"), "",
        )  # fmt: skip

    def otel(r: list[str]) -> Row | None:
        res = pydict(get(r, "ResourceAttributes"))
        if res is None:
            return None
        return (
            parse_ts(get(r, "Timestamp")), get(r, "TraceId"), get(r, "SpanId"),
            get(r, "ParentSpanId"), get(r, "SpanName"), get(r, "SpanKind"),
            get(r, "ServiceName"), _int(get(r, "Duration")), get(r, "StatusCode"),
            get(r, "StatusMessage"), res.get("k8s.pod.name", ""),
        )  # fmt: skip

    return otel


NORMALIZERS: dict[str, Callable[[list[str]], Normalizer]] = {
    "objects": objects,
    "events": events,
    "logs": logs,
    "spans": spans,
}


def metric_labels(names: list[str], values: list[str]) -> dict[str, str] | None:
    """Label columns after ``metric_name, timestamp, value``; a ``tags`` dict literal is merged
    in without overriding the named columns. Empty cells are dropped. None when ``tags`` is not
    a dict literal (the row is rejected: losing its labels could merge distinct series)."""
    labels = {k: v for k, v in zip(names, values, strict=False) if v != "" and k != "tags"}
    if "tags" in names:
        i = names.index("tags")
        tags = pydict(values[i]) if i < len(values) else {}
        if tags is None:
            return None
        for k, v in tags.items():
            labels.setdefault(str(k), str(v))
    return labels


def alert_items(doc: Any) -> list[dict[str, Any]]:
    """Alerts from a bare list or the Prometheus API wrapper ``{"data": {"alerts": [...]}}``."""
    if isinstance(doc, dict):
        doc = (doc.get("data") or {}).get("alerts", [])
    return [a for a in doc if isinstance(a, dict)] if isinstance(doc, list) else []
