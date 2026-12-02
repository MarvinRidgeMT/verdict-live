"""Jaeger query-API read helpers (also wrapped by the baseline's jaeger_search tool)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mcp_read.httpread import bounded_get
from mcp_read.kube import HttpSession
from mcp_read.timeutil import iso, now_utc

TIMEOUT_S = 10.0
MAX_SEARCH_LIMIT = 50
MAX_TREE_SPANS = 150
_TRACE_ID_RE = re.compile(r"^[0-9a-fA-F]{1,32}$")

# Online Boutique's static call graph (caller -> callees), used when Jaeger's dependency API
# returns nothing (for example right after Jaeger restarts).
BOUTIQUE_CALLS: dict[str, tuple[str, ...]] = {
    "frontend": (
        "adservice",
        "cartservice",
        "checkoutservice",
        "currencyservice",
        "productcatalogservice",
        "recommendationservice",
        "shippingservice",
    ),
    "checkoutservice": (
        "cartservice",
        "currencyservice",
        "emailservice",
        "paymentservice",
        "productcatalogservice",
        "shippingservice",
    ),
    "recommendationservice": ("productcatalogservice",),
    "cartservice": ("redis-cart",),
    "loadgenerator": ("frontend",),
}


@dataclass
class JaegerClient:
    """Read client for Jaeger's query service.

    Jaeger v2.19+ removed trace search (``GET /api/traces``) and ``/api/services`` from the
    internal JSON API; they live under the OTLP-based ``/api/v3``. Older releases only have the
    internal API. ``api`` is ``"auto"`` (probe v3, fall back to legacy), ``"v3"`` or ``"legacy"``.
    Either way traces come back in the legacy shape (spans with spanID/references/tags) so the
    summaries below work on both. ``/api/dependencies`` exists in both and is always used.
    """

    base_url: str
    http: HttpSession
    timeout_s: float = TIMEOUT_S
    api: str = "auto"

    def _raw(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = bounded_get(self.http, self.base_url.rstrip("/") + path, params, self.timeout_s)
        if resp.status_code == 404:
            raise LookupError("not found")
        if resp.status_code >= 400:
            raise RuntimeError(f"Jaeger returned HTTP {resp.status_code} for {path}")
        return resp.json()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return (self._raw(path, params) or {}).get("data")

    def _use_v3(self) -> bool:
        if self.api == "auto":
            try:
                self._raw("/api/v3/services")
                self.api = "v3"
            except LookupError:
                self.api = "legacy"
        return self.api == "v3"

    def services(self) -> list[str]:
        if self._use_v3():
            return sorted((self._raw("/api/v3/services") or {}).get("services") or [])
        return sorted(self._get("/api/services") or [])

    def search(
        self, service: str, start_s: float, end_s: float, limit: int, errors_only: bool = False
    ) -> list[dict[str, Any]]:
        """Up to ``limit`` traces through ``service`` that started in [start_s, end_s]."""
        limit = max(1, min(int(limit), MAX_SEARCH_LIMIT * 2))
        if self._use_v3():
            # v3 has no error filter; over-fetch and keep error traces client-side.
            depth = min(max(limit * 5, 50), 200) if errors_only else limit
            params = {
                "query.service_name": service,
                "query.start_time_min": iso(datetime.fromtimestamp(start_s, UTC)),
                "query.start_time_max": iso(datetime.fromtimestamp(end_s, UTC)),
                "query.search_depth": str(depth),
            }
            try:
                traces = otlp_to_traces((self._raw("/api/v3/traces", params) or {}).get("result"))
            except LookupError:  # v3 answers 404 "No traces found"
                return []
            if errors_only:
                traces = [t for t in traces if any(span_is_error(s) for s in t["spans"])]
            return traces[:limit]
        params = {
            "service": service,
            "start": str(int(start_s * 1_000_000)),
            "end": str(int(end_s * 1_000_000)),
            "limit": str(limit),
        }
        if errors_only:
            params["tags"] = json.dumps({"error": "true"})
        return self._get("/api/traces", params) or []

    def trace(self, trace_id: str) -> dict[str, Any]:
        if not _TRACE_ID_RE.match(trace_id or ""):
            raise ValueError(f"invalid trace id: {trace_id!r}")
        if self._use_v3():
            traces = otlp_to_traces((self._raw(f"/api/v3/traces/{trace_id}") or {}).get("result"))
        else:
            traces = self._get(f"/api/traces/{trace_id}") or []
        if not traces:
            raise LookupError("not found")
        return traces[0]

    def callers(self, service: str, end_s: float, lookback_s: float) -> list[str]:
        """Direct callers of ``service`` from Jaeger's dependency graph (static fallback)."""
        try:
            deps = self._get(
                "/api/dependencies",
                {"endTs": str(int(end_s * 1000)), "lookback": str(int(lookback_s * 1000))},
            )
        except (RuntimeError, LookupError, ValueError, AttributeError):
            deps = None
        found = sorted(
            {
                d["parent"]
                for d in deps or []
                if d.get("child") == service and d.get("parent") != service
            }
        )
        if found:
            return found
        return sorted(caller for caller, callees in BOUTIQUE_CALLS.items() if service in callees)


# -- summaries ---------------------------------------------------------------------------------


def _tags(obj: dict[str, Any]) -> dict[str, Any]:
    return {t.get("key"): t.get("value") for t in obj.get("tags") or []}


def span_is_error(span: dict[str, Any]) -> bool:
    tags = _tags(span)
    return str(tags.get("error", "")).lower() == "true" or tags.get("otel.status_code") == "ERROR"


def span_error_message(span: dict[str, Any]) -> str | None:
    tags = _tags(span)
    for key in (
        "otel.status_description",
        "error.message",
        "exception.message",
        "rpc.grpc.status_code",
    ):
        if tags.get(key) not in (None, ""):
            return f"{key}={tags[key]}"
    for log in span.get("logs") or []:
        fields = {f.get("key"): f.get("value") for f in log.get("fields") or []}
        if fields.get("exception.message") or fields.get("message"):
            return str(fields.get("exception.message") or fields.get("message"))[:200]
    return None


def _service_of(trace: dict[str, Any], span: dict[str, Any]) -> str:
    return (trace.get("processes") or {}).get(span.get("processID"), {}).get("serviceName", "?")


def _root(trace: dict[str, Any]) -> dict[str, Any] | None:
    spans = trace.get("spans") or []
    ids = {s.get("spanID") for s in spans}
    roots = [
        s
        for s in spans
        if not any(
            r.get("refType") == "CHILD_OF" and r.get("spanID") in ids
            for r in s.get("references") or []
        )
    ]
    pool = roots or spans
    return min(pool, key=lambda s: s.get("startTime", 0)) if pool else None


def trace_summary(trace: dict[str, Any]) -> dict[str, Any]:
    spans = trace.get("spans") or []
    if not spans:
        return {"trace_id": trace.get("traceID", ""), "spans": 0}
    start_us = min(s.get("startTime", 0) for s in spans)
    end_us = max(s.get("startTime", 0) + s.get("duration", 0) for s in spans)
    root = _root(trace) or spans[0]
    errors = [s for s in spans if span_is_error(s)]
    first_err = next((m for m in (span_error_message(s) for s in errors) if m), None)
    return {
        "trace_id": trace.get("traceID", ""),
        "root": f"{_service_of(trace, root)}:{root.get('operationName', '')}",
        "start": iso(datetime.fromtimestamp(start_us / 1e6, UTC)),
        "duration_ms": round((end_us - start_us) / 1000, 3),
        "spans": len(spans),
        "error_spans": len(errors),
        "services": sorted({_service_of(trace, s) for s in spans}),
        "first_error": first_err,
    }


TELEMETRY_OPERATIONS = ("opentelemetry.proto.collector.",)


def is_telemetry_noise(summary: dict[str, Any]) -> bool:
    """A trace that is only the app exporting its own telemetry (OTLP Export calls)."""
    root = summary.get("root", "")
    op = root.split(":", 1)[1] if ":" in root else root
    return op.startswith(TELEMETRY_OPERATIONS)


def span_tree(trace: dict[str, Any], max_spans: int = MAX_TREE_SPANS) -> list[str]:
    """Indented span tree, children ordered by start time."""
    spans = sorted(trace.get("spans") or [], key=lambda s: s.get("startTime", 0))
    by_id = {s.get("spanID"): s for s in spans}
    children: dict[str | None, list[dict[str, Any]]] = {}
    for s in spans:
        parent = next(
            (
                r.get("spanID")
                for r in s.get("references") or []
                if r.get("refType") == "CHILD_OF" and r.get("spanID") in by_id
            ),
            None,
        )
        children.setdefault(parent, []).append(s)
    lines: list[str] = []

    def walk(span: dict[str, Any], depth: int) -> None:
        if len(lines) >= max_spans:
            return
        status = "ERROR" if span_is_error(span) else "ok"
        msg = span_error_message(span) if status == "ERROR" else None
        lines.append(
            f"{'  ' * depth}- {_service_of(trace, span)} {span.get('operationName', '')}"
            f" {span.get('duration', 0) / 1000:.1f}ms {status}" + (f" ({msg})" if msg else "")
        )
        for child in children.get(span.get("spanID"), []):
            walk(child, depth + 1)

    for root in children.get(None, []):
        walk(root, 0)
    if len(spans) > len(lines):
        lines.append(f"... {len(spans) - len(lines)} more spans omitted")
    return lines


def now_s() -> float:
    return now_utc().timestamp()


# -- OTLP (api/v3) -> legacy trace shape ---------------------------------------------------------

_OTLP_ERROR = (2, "2", "STATUS_CODE_ERROR")


def _otlp_value(value: dict[str, Any]) -> Any:
    for key in ("stringValue", "boolValue", "intValue", "doubleValue"):
        if key in value:
            return value[key]
    if "arrayValue" in value:
        return [_otlp_value(v) for v in value["arrayValue"].get("values") or []]
    return json.dumps(value)[:200]


def _otlp_attrs(attrs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [{"key": a.get("key"), "value": _otlp_value(a.get("value") or {})} for a in attrs or []]


def otlp_to_traces(result: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Convert an OTLP TracesData JSON object (api/v3 ``result``) into legacy-shaped traces."""
    traces: dict[str, dict[str, Any]] = {}
    for r_index, rs in enumerate((result or {}).get("resourceSpans") or []):
        resource = {
            a["key"]: a["value"] for a in _otlp_attrs(rs.get("resource", {}).get("attributes"))
        }
        pid = f"p{r_index}"
        for ss in rs.get("scopeSpans") or []:
            for span in ss.get("spans") or []:
                trace_id = str(span.get("traceId", "")).lower()
                trace = traces.setdefault(
                    trace_id, {"traceID": trace_id, "spans": [], "processes": {}}
                )
                trace["processes"][pid] = {"serviceName": str(resource.get("service.name", "?"))}
                start = int(span.get("startTimeUnixNano") or 0)
                end = int(span.get("endTimeUnixNano") or start)
                tags = _otlp_attrs(span.get("attributes"))
                status = span.get("status") or {}
                if status.get("code") in _OTLP_ERROR:
                    tags.append({"key": "error", "value": "true"})
                    tags.append({"key": "otel.status_code", "value": "ERROR"})
                    if status.get("message"):
                        tags.append({"key": "otel.status_description", "value": status["message"]})
                parent = span.get("parentSpanId")
                trace["spans"].append(
                    {
                        "traceID": trace_id,
                        "spanID": span.get("spanId", ""),
                        "operationName": span.get("name", ""),
                        "references": [
                            {"refType": "CHILD_OF", "traceID": trace_id, "spanID": parent}
                        ]
                        if parent
                        else [],
                        "startTime": start // 1000,
                        "duration": max(0, end - start) // 1000,
                        "tags": tags,
                        "logs": [
                            {
                                "timestamp": int(e.get("timeUnixNano") or 0) // 1000,
                                "fields": [
                                    {"key": "event", "value": e.get("name", "")},
                                    *_otlp_attrs(e.get("attributes")),
                                ],
                            }
                            for e in span.get("events") or []
                        ],
                        "processID": pid,
                    }
                )
    return list(traces.values())
