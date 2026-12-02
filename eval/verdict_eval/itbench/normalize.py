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
def pydict(text: str) -> dict[str, Any]:
    """A Python dict literal (``{'k8s.pod.name': 'x'}``) as written by the exporter, or {}."""
    if not text or not text.startswith("{"):
        return {}
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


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


def _unwrap(body: dict[str, Any]) -> dict[str, Any]:
    obj = body.get("object")
    return obj if isinstance(obj, dict) and "kind" not in body else body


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
        try:
            obj = _unwrap(json.loads(get(r, "Body")))
        except ValueError:
            return None
        meta = obj.get("metadata") or {}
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
        try:
            body = json.loads(get(r, "Body"))
        except ValueError:
            return None
        ev = _unwrap(body)
        meta = ev.get("metadata") or {}
        watch = body.get("type", "") if ev is not body else ""
        about = ev.get("regarding") or ev.get("involvedObject") or {}
        source = ev.get("deprecatedSource") or ev.get("source") or {}
        series = ev.get("series") or {}
        return (
            parse_ts(get(r, "Timestamp")),
            about.get("namespace") or (ev.get("metadata") or {}).get("namespace", ""),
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

    def otel(r: list[str]) -> Row:
        res = pydict(get(r, "ResourceAttributes"))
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

    def otel(r: list[str]) -> Row:
        res = pydict(get(r, "ResourceAttributes"))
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


def metric_labels(names: list[str], values: list[str]) -> dict[str, str]:
    """Label columns after ``metric_name, timestamp, value``; a ``tags`` dict literal is merged
    in without overriding the named columns. Empty cells are dropped."""
    labels = {k: v for k, v in zip(names, values, strict=False) if v != "" and k != "tags"}
    if "tags" in names:
        i = names.index("tags")
        tags = pydict(values[i]) if i < len(values) else {}
        for k, v in tags.items():
            labels.setdefault(str(k), str(v))
    return labels


def alert_items(doc: Any) -> list[dict[str, Any]]:
    """Alerts from a bare list or the Prometheus API wrapper ``{"data": {"alerts": [...]}}``."""
    if isinstance(doc, dict):
        doc = (doc.get("data") or {}).get("alerts", [])
    return [a for a in doc if isinstance(a, dict)] if isinstance(doc, list) else []
