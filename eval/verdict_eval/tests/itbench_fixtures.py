"""A tiny ITBench-shaped scenario, written in either of the two snapshot formats.

ITBench-AA revision 76df38a8 ships 5 scenarios in a "flat" format (snake_case columns) and 35 in
the raw OpenTelemetry ClickHouse export ("otel": Timestamp, Body, ResourceAttributes, ...), where
Kubernetes objects and events are k8sobjectsreceiver log records. Both carry the same incident
here, so tests run against both.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

NS = "otel-demo"
# Planted in ground_truth.yaml; must never appear in anything an agent can read.
CANARY = "GT-CANARY-7f3a9c"
TRACE_1 = "a" * 32
TRACE_2 = "b" * 32
CART_POD = "cart-7d4b9c-x2k1p"
FE_POD = "frontend-5f6d-abcde"


def _cell(v: str) -> str:
    if any(c in v for c in '\t\n"'):
        return '"' + v.replace('"', '""') + '"'
    return v


def _tsv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    lines = ["\t".join(header)] + ["\t".join(_cell(str(v)) for v in r) for r in rows]
    path.write_text("\n".join(lines) + "\n")


def _obj(kind: str, name: str, **extra) -> dict:
    meta = {"name": name, "namespace": NS, "uid": f"uid-{name}", "resourceVersion": "1"}
    meta.update(extra.pop("metadata", {}))
    return {"apiVersion": "v1", "kind": kind, "metadata": meta, **extra}


def _pod(name: str, rs: str, waiting: str | None, restarts: int, sidecar: bool = False) -> dict:
    state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    return _obj(
        "Pod",
        name,
        metadata={
            "creationTimestamp": "2026-03-12T21:00:00Z",
            "ownerReferences": [{"kind": "ReplicaSet", "name": rs}],
            "labels": {"app": name.rsplit("-", 2)[0]},
        },
        spec={
            "nodeName": "node-1",
            "containers": [{"name": "main", "image": "img:1"}]
            + ([{"name": "sidecar", "image": "img:2"}] if sidecar else []),
        },
        status={
            "phase": "Running",
            "containerStatuses": [
                {"name": "main", "ready": waiting is None, "restartCount": restarts, "state": state}
            ],
        },
    )


def _alert(name: str, service: str, active: str) -> dict:
    return {
        "labels": {"alertname": name, "service_name": service, "namespace": NS},
        "annotations": {"description": f"{name} on {service}"},
        "state": "firing",
        "activeAt": active,
        "value": "1e+00",
    }


# Newest telemetry row (pull round 2); alert files go on until 21:40:00.5, as in the real data.
TELEMETRY_END = datetime(2026, 3, 12, 21, 39, tzinfo=UTC)
ROUND_1 = "2026-03-12 21:31:00.000000001"
ROUND_2 = "2026-03-12 21:39:00.000000001"  # k8sobjectsreceiver pulls every object each round
OLD_POD = "cart-7d4b9c-old11"  # in round 1 only: deleted before the end of the snapshot
SYSTEM_PODS = [
    {**_pod(f"coredns-{i}", "coredns", None, 0), "metadata": {"name": f"coredns-{i}",
     "namespace": "kube-system"}} for i in range(4)
]  # fmt: skip
_STABLE = [
    _pod(FE_POD, "frontend-5f6d", None, 0, sidecar=True),
    _obj(
        "ReplicaSet",
        "cart-7d4b9c",
        metadata={"ownerReferences": [{"kind": "Deployment", "name": "cart"}]},
    ),
    _obj("Deployment", "cart", spec={"replicas": 1}, status={"availableReplicas": 0}),
    _obj("ConfigMap", "flagd-config", data={"demo.flagd.json": '{"cartFailure": "on"}'}),
    _obj("Secret", "db-pass", data={"password": "c2VjcmV0"}),
    *SYSTEM_PODS,
]
OBJECTS = (
    [(ROUND_1, o) for o in (_pod(CART_POD, "cart-7d4b9c", None, 0), _pod(OLD_POD, "x", None, 0))]
    + [(ROUND_1, o) for o in _STABLE]
    + [(ROUND_2, _pod(CART_POD, "cart-7d4b9c", "CrashLoopBackOff", 4))]
    + [(ROUND_2, o) for o in _STABLE]
)
# The events files are watch streams: one Event can appear as ADDED, MODIFIED (count bumped)
# and DELETED. Real snapshots delete in bursts: clean-up before the incident window (honored)
# and teardown at the very end of capture (ignored, or the incident's own events vanish).
# (ts, type, reason, message, count, kind, name, first, last, source, watch, uid)
EVENTS = [
    ("2026-03-12 21:36:00.0", "Warning", "BackOff", "Back-off restarting", 3, "Pod", CART_POD,
     "2026-03-12T21:33:00Z", "2026-03-12T21:36:00Z", "kubelet", "ADDED", "uid-backoff"),
    ("2026-03-12 21:37:30.0", "Warning", "BackOff", "Back-off restarting", 5, "Pod", CART_POD,
     "2026-03-12T21:33:00Z", "2026-03-12T21:37:30Z", "kubelet", "MODIFIED", "uid-backoff"),
    ("2026-03-12 21:10:00.0", "Normal", "Scheduled", "old event", 1, "Pod", FE_POD,
     "2026-03-12T21:10:00Z", "2026-03-12T21:10:00Z", "scheduler", "ADDED", "uid-sched"),
    ("2026-03-12 21:20:00.0", "Normal", "Killing", "stopping container", 1, "Pod", OLD_POD,
     "2026-03-12T21:20:00Z", "2026-03-12T21:20:00Z", "kubelet", "ADDED", "uid-kill"),
    ("2026-03-12 21:25:00.0", "Normal", "Killing", "stopping container", 1, "Pod", OLD_POD,
     "2026-03-12T21:20:00Z", "2026-03-12T21:20:00Z", "kubelet", "DELETED", "uid-kill"),
    ("2026-03-12 21:38:50.0", "Warning", "BackOff", "Back-off restarting", 5, "Pod", CART_POD,
     "2026-03-12T21:33:00Z", "2026-03-12T21:37:30Z", "kubelet", "DELETED", "uid-backoff"),
]  # fmt: skip
# (ts, severity, service, body, pod)
LOGS = [
    (f"2026-03-12 21:3{i}:00.0", "ERROR", "cart", f"cart line {i}", CART_POD) for i in range(1, 9)
]
LOGS.append(("2026-03-12 21:38:30.0", "INFO", "frontend", "fe says\nsecond line", FE_POD))
# (ts, trace, span, parent, name, kind, service, duration_ns, status, message, pod)
SPANS = [
    ("2026-03-12 21:38:00.0", TRACE_1, "1" * 16, "", "GET /cart", "Server", "frontend",
     50_000_000, "Error", "upstream failed", FE_POD),
    ("2026-03-12 21:38:00.01", TRACE_1, "2" * 16, "1" * 16, "/oteldemo.CartService/GetCart",
     "Client", "frontend", 40_000_000, "Error", 'rpc error:\n\tstatus = "UNAVAILABLE"', FE_POD),
    ("2026-03-12 21:38:00.02", TRACE_1, "3" * 16, "2" * 16, "GetCart", "Server", "cart",
     30_000_000, "Error", "redis down", CART_POD),
    ("2026-03-12 21:39:00.0", TRACE_2, "4" * 16, "", "GET /", "Server", "frontend", 5_000_000,
     "Unset", "", FE_POD),
]  # fmt: skip


def _resource(pod: str) -> str:
    return repr({"k8s.namespace.name": NS, "k8s.pod.name": pod, "k8s.deployment.name": "x"})


def _write_flat(d: Path) -> None:
    _tsv(
        d / "k8s_objects_raw.tsv",
        ["timestamp", "body", "namespace", "resource_type", "object_kind", "object_name",
         "api_version"],
        [[ts, json.dumps(o), o["metadata"]["namespace"], o["kind"].lower() + "s", o["kind"],
          o["metadata"]["name"], "v1"] for ts, o in OBJECTS],
    )  # fmt: skip
    _tsv(
        d / "k8s_events_raw.tsv",
        ["timestamp", "namespace", "event_type", "reason", "message", "event_time",
         "event_count", "event_kind", "object_kind", "object_name", "object_namespace",
         "source_component"],
        [[ts, NS, watch, reason, msg, last, str(n), typ, kind, name, NS, src]
         for ts, typ, reason, msg, n, kind, name, _first, last, src, watch, _uid in EVENTS],
    )  # fmt: skip
    _tsv(
        d / "otel_logs_raw.tsv",
        ["timestamp", "trace_id", "span_id", "trace_flags", "severity_text", "severity_number",
         "service_name", "body", "k8s_namespace", "k8s_pod_name", "url_path"],
        [[ts, "", "", "0", sev, "9", svc, body, NS, pod, ""] for ts, sev, svc, body, pod in LOGS],
    )  # fmt: skip
    _tsv(
        d / "otel_traces_raw.tsv",
        ["timestamp", "trace_id", "span_id", "parent_span_id", "trace_state", "span_name",
         "span_kind", "service_name", "scope_name", "scope_version", "duration", "status_code",
         "status_message", "duration_ms"],
        [[ts, t, s, p, "", name, kind, svc, "s", "1", str(dur), st, msg, str(dur / 1e6)]
         for ts, t, s, p, name, kind, svc, dur, st, msg, _pod in SPANS],
    )  # fmt: skip
    _tsv(
        d / "metrics" / f"pod_{CART_POD}_raw.tsv",
        ["metric_name", "timestamp", "value", "pod_name", "namespace"],
        [["container_memory_working_set_bytes", f"2026-03-12 21:3{i}:00.000", str(100 + i),
          CART_POD, NS] for i in range(10)]
        # Two containers' counters under one label set (the flat files dropped the container
        # label): same series, same timestamp, different values.
        + [["container_cpu_usage_seconds_total", f"2026-03-12 21:3{i}:00.000", str(v * i),
            CART_POD, NS] for i in range(10) for v in (1, 50)],
    )  # fmt: skip
    _tsv(
        d / "metrics" / "service_frontend_raw.tsv",
        ["metric_name", "timestamp", "value", "service_name", "namespace", "bucket_le",
         "metric_type", "status_code"],
        [["traces_span_metrics_calls_total", f"2026-03-12 21:3{i}:00.000", str(10 * i),
          "frontend", NS, "", "calls", code]
         for i in range(10) for code in ("STATUS_CODE_ERROR", "STATUS_CODE_UNSET")],
    )  # fmt: skip


OTEL_LOG_HEADER = [
    "Timestamp", "TimestampTime", "TraceId", "SpanId", "TraceFlags", "SeverityText",
    "SeverityNumber", "ServiceName", "Body", "ResourceSchemaUrl", "ResourceAttributes",
    "ScopeSchemaUrl", "ScopeName", "ScopeVersion", "ScopeAttributes", "LogAttributes",
    "EventName",
]  # fmt: skip
K8S_SCOPE = "github.com/open-telemetry/opentelemetry-collector-contrib/receiver/k8sobjectsreceiver"


def _otel_log(ts: str, body: str, resource: str = "{}", svc: str = "", sev: str = "") -> list:
    return [ts, ts[:19], "", "", "0", sev, "0", svc, body, "", resource, "", K8S_SCOPE, "1.0.0",
            "{}", "{}", ""]  # fmt: skip


def _event_body(e: tuple) -> dict:
    ts, typ, reason, msg, n, kind, name, first, last, src, watch, uid = e
    meta = {"name": f"{name}.{uid}", "namespace": NS, "uid": uid}
    if uid != "uid-sched":  # events.k8s.io/v1
        obj = {"apiVersion": "events.k8s.io/v1", "kind": "Event", "type": typ, "reason": reason,
               "note": msg, "regarding": {"kind": kind, "name": name, "namespace": NS},
               "deprecatedCount": n, "deprecatedFirstTimestamp": first,
               "deprecatedLastTimestamp": last, "deprecatedSource": {"component": src},
               "metadata": meta}  # fmt: skip
    else:  # core v1
        obj = {"apiVersion": "v1", "kind": "Event", "type": typ, "reason": reason, "message": msg,
               "involvedObject": {"kind": kind, "name": name, "namespace": NS}, "count": n,
               "firstTimestamp": first, "lastTimestamp": last, "source": {"component": src},
               "metadata": meta}  # fmt: skip
    return {"object": obj, "type": watch}


def _write_otel(d: Path) -> None:
    _tsv(
        d / "k8s_objects_raw.tsv",
        OTEL_LOG_HEADER,
        [
            _otel_log(ts, json.dumps(o), repr({"k8s.namespace.name": o["metadata"]["namespace"]}))
            for ts, o in OBJECTS
        ],
    )
    _tsv(
        d / "k8s_events_raw.tsv",
        OTEL_LOG_HEADER,
        [_otel_log(e[0], json.dumps(_event_body(e))) for e in EVENTS],
    )
    _tsv(
        d / "otel_logs_raw.tsv",
        OTEL_LOG_HEADER[:-1],
        [_otel_log(ts, body, _resource(pod), svc, sev)[:-1] for ts, sev, svc, body, pod in LOGS],
    )
    _tsv(
        d / "otel_traces_raw.tsv",
        ["Timestamp", "TraceId", "SpanId", "ParentSpanId", "TraceState", "SpanName", "SpanKind",
         "ServiceName", "ResourceAttributes", "ScopeName", "ScopeVersion", "SpanAttributes",
         "Duration", "StatusCode", "StatusMessage", "Events.Timestamp", "Events.Name",
         "Events.Attributes", "Links.TraceId", "Links.SpanId", "Links.TraceState",
         "Links.Attributes"],
        [[ts, t, s, p, "", name, kind, svc, _resource(pod), "s", "1", "{}", str(dur), st, msg,
          "[]", "[]", "[]", "[]", "[]", "[]", "[]"]
         for ts, t, s, p, name, kind, svc, dur, st, msg, pod in SPANS],
    )  # fmt: skip
    tags = repr({"container": "main", "pod": CART_POD, "namespace": NS})
    _tsv(
        d / "metrics" / f"pod_{CART_POD}_raw.tsv",
        ["metric_name", "timestamp", "value", "pod_name", "namespace", "tags"],
        [["container_memory_working_set_bytes", f"2026-03-12 21:3{i}:00.000", str(100 + i),
          CART_POD, NS, tags] for i in range(10)]
        + [["container_cpu_usage_seconds_total", f"2026-03-12 21:3{i}:00.000", str(v * i),
            CART_POD, NS, repr({"container": c, "pod": CART_POD})]
           for i in range(10) for v, c in ((1, "main"), (50, "sidecar"))],
    )  # fmt: skip
    _tsv(
        d / "metrics" / "service_frontend_raw.tsv",
        ["metric_name", "timestamp", "value", "service_name", "namespace", "bucket_le", "tags",
         "metric_type", "status_code"],
        [["traces_span_metrics_calls_total", f"2026-03-12 21:3{i}:00.000", str(10 * i),
          "frontend", NS, "", repr({"job": "otel-collector"}), "calls", code]
         for i in range(10) for code in ("STATUS_CODE_ERROR", "STATUS_CODE_UNSET")],
    )  # fmt: skip


def write_scenario(root: Path, fmt: str = "flat", single_alert_file: bool = False) -> Path:
    """A scenario dir laid out like ``sre/Scenario-N`` in ArtificialAnalysis/ITBench-AA."""
    d = root / "Scenario-77"
    (d / "metrics").mkdir(parents=True)
    (d / "ground_truth.yaml").write_text(f"groups:\n  - id: {CANARY}\n    root_cause: true\n")
    first = [_alert("Watchdog", "", "2026-03-12T21:00:00Z")]
    last = first + [_alert("RequestErrorRate", "frontend", "2026-03-12T21:35:00Z")]
    if single_alert_file:  # Scenario-11's layout, in the Prometheus API wrapper
        wrapped = {"status": "success", "data": {"alerts": last}, "timestamp": "x"}
        name = "alerts_in_alerting_state_2026-03-12T214000.500000Z.json"
        (d / name).write_text(json.dumps(wrapped))
    else:
        (d / "alerts").mkdir()
        (d / "alerts" / "alerts_at_2026-03-12T21-30-00.000000.json").write_text(json.dumps(first))
        (d / "alerts" / "alerts_at_2026-03-12T21-40-00.500000.json").write_text(json.dumps(last))
    {"flat": _write_flat, "otel": _write_otel}[fmt](d)
    return d
