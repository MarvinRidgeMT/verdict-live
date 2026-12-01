"""A tiny ITBench-shaped scenario directory for the itbench tests."""

from __future__ import annotations

import json
from pathlib import Path

NS = "otel-demo"
# Planted in ground_truth.yaml; must never appear in anything an agent can read.
CANARY = "GT-CANARY-7f3a9c"


def _tsv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    def cell(v: str) -> str:
        if any(c in v for c in '\t\n"'):
            return '"' + v.replace('"', '""') + '"'
        return v

    lines = ["\t".join(header)] + ["\t".join(cell(v) for v in r) for r in rows]
    path.write_text("\n".join(lines) + "\n")


def _obj(kind: str, name: str, **extra) -> dict:
    meta = {"name": name, "namespace": NS, "uid": f"uid-{name}", "resourceVersion": "1"}
    meta.update(extra.pop("metadata", {}))
    return {"apiVersion": "v1", "kind": kind, "metadata": meta, **extra}


def _pod(name: str, rs: str, waiting: str | None, restarts: int) -> dict:
    state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    return _obj(
        "Pod",
        name,
        metadata={
            "creationTimestamp": "2026-03-12T21:00:00Z",
            "ownerReferences": [{"kind": "ReplicaSet", "name": rs}],
            "labels": {"app": name.rsplit("-", 2)[0]},
        },
        spec={"nodeName": "node-1", "containers": [{"name": "main", "image": "img:1"}]},
        status={
            "phase": "Running",
            "containerStatuses": [
                {"name": "main", "ready": waiting is None, "restartCount": restarts, "state": state}
            ],
        },
    )


def write_scenario(root: Path) -> Path:
    """A scenario dir laid out like ``sre/Scenario-N`` in ArtificialAnalysis/ITBench-AA."""
    d = root / "Scenario-77"
    (d / "alerts").mkdir(parents=True)
    (d / "metrics").mkdir()
    (d / "ground_truth.yaml").write_text(f"groups:\n  - id: {CANARY}\n    root_cause: true\n")

    def alert(name: str, service: str, active: str) -> dict:
        return {
            "labels": {"alertname": name, "service_name": service, "namespace": NS},
            "annotations": {"description": f"{name} on {service}"},
            "state": "firing",
            "activeAt": active,
            "value": "1e+00",
        }

    (d / "alerts" / "alerts_at_2026-03-12T21-30-00.000000.json").write_text(
        json.dumps([alert("Watchdog", "", "2026-03-12T21:00:00Z")])
    )
    (d / "alerts" / "alerts_at_2026-03-12T21-40-00.500000.json").write_text(
        json.dumps(
            [
                alert("Watchdog", "", "2026-03-12T21:00:00Z"),
                alert("RequestErrorRate", "frontend", "2026-03-12T21:35:00Z"),
            ]
        )
    )

    old_cart = _pod("cart-7d4b9c-x2k1p", "cart-7d4b9c", None, 0)
    new_cart = _pod("cart-7d4b9c-x2k1p", "cart-7d4b9c", "CrashLoopBackOff", 4)
    fe = _pod("frontend-5f6d-abcde", "frontend-5f6d", None, 0)
    rs = _obj(
        "ReplicaSet",
        "cart-7d4b9c",
        metadata={"ownerReferences": [{"kind": "Deployment", "name": "cart"}]},
    )
    dep = _obj("Deployment", "cart", spec={"replicas": 1}, status={"availableReplicas": 0})
    cm = _obj("ConfigMap", "flagd-config", data={"demo.flagd.json": '{"cartFailure": "on"}'})
    secret = _obj("Secret", "db-pass", data={"password": "c2VjcmV0"})
    objects = [
        ("2026-03-12 21:31:00.000000001", old_cart),
        ("2026-03-12 21:39:00.000000001", new_cart),
        ("2026-03-12 21:31:00.000000001", fe),
        ("2026-03-12 21:31:00.000000001", rs),
        ("2026-03-12 21:31:00.000000001", dep),
        ("2026-03-12 21:31:00.000000001", cm),
        ("2026-03-12 21:31:00.000000001", secret),
    ]
    _tsv(
        d / "k8s_objects_raw.tsv",
        [
            "timestamp",
            "body",
            "namespace",
            "resource_type",
            "object_kind",
            "object_name",
            "api_version",
        ],
        [
            [ts, json.dumps(o), NS, o["kind"].lower() + "s", o["kind"], o["metadata"]["name"], "v1"]
            for ts, o in objects
        ],
    )
    _tsv(
        d / "k8s_events_raw.tsv",
        [
            "timestamp",
            "namespace",
            "event_type",
            "reason",
            "message",
            "event_time",
            "event_count",
            "event_kind",
            "object_kind",
            "object_name",
            "object_namespace",
            "source_component",
        ],
        [
            [
                "2026-03-12 21:36:00.0",
                NS,
                "ADDED",
                "BackOff",
                "Back-off restarting",
                "2026-03-12T21:36:00Z",
                "3",
                "Warning",
                "Pod",
                "cart-7d4b9c-x2k1p",
                NS,
                "kubelet",
            ],
            [
                "2026-03-12 21:10:00.0",
                NS,
                "ADDED",
                "Scheduled",
                "old event",
                "2026-03-12T21:10:00Z",
                "1",
                "Normal",
                "Pod",
                "frontend-5f6d-abcde",
                NS,
                "scheduler",
            ],
        ],
    )
    _tsv(
        d / "otel_logs_raw.tsv",
        [
            "timestamp",
            "trace_id",
            "span_id",
            "trace_flags",
            "severity_text",
            "severity_number",
            "service_name",
            "body",
            "k8s_namespace",
            "k8s_pod_name",
            "url_path",
        ],
        [
            [
                f"2026-03-12 21:3{i}:00.0",
                "",
                "",
                "0",
                "ERROR",
                "17",
                "cart",
                f"cart line {i}",
                NS,
                "cart-7d4b9c-x2k1p",
                "",
            ]
            for i in range(1, 9)
        ]
        + [
            [
                "2026-03-12 21:38:30.0",
                "",
                "",
                "0",
                "INFO",
                "9",
                "frontend",
                "fe says\nsecond line",
                NS,
                "frontend-5f6d-abcde",
                "",
            ]
        ],
    )
    t1 = "a" * 32
    t2 = "b" * 32
    _tsv(
        d / "otel_traces_raw.tsv",
        [
            "timestamp",
            "trace_id",
            "span_id",
            "parent_span_id",
            "trace_state",
            "span_name",
            "span_kind",
            "service_name",
            "scope_name",
            "scope_version",
            "duration",
            "status_code",
            "status_message",
            "duration_ms",
        ],
        [
            [
                "2026-03-12 21:38:00.0",
                t1,
                "1111111111111111",
                "",
                "",
                "GET /cart",
                "Server",
                "frontend",
                "s",
                "1",
                "50000000",
                "Error",
                "upstream failed",
                "50.0",
            ],
            [
                "2026-03-12 21:38:00.01",
                t1,
                "2222222222222222",
                "1111111111111111",
                "",
                "/oteldemo.CartService/GetCart",
                "Client",
                "frontend",
                "s",
                "1",
                "40000000",
                "Error",
                'rpc error:\n\tstatus = "UNAVAILABLE"',
                "40.0",
            ],
            [
                "2026-03-12 21:38:00.02",
                t1,
                "3333333333333333",
                "2222222222222222",
                "",
                "GetCart",
                "Server",
                "cart",
                "s",
                "1",
                "30000000",
                "Error",
                "redis down",
                "30.0",
            ],
            [
                "2026-03-12 21:39:00.0",
                t2,
                "4444444444444444",
                "",
                "",
                "GET /",
                "Server",
                "frontend",
                "s",
                "1",
                "5000000",
                "Unset",
                "",
                "5.0",
            ],
        ],
    )
    _tsv(
        d / "metrics" / "pod_cart-7d4b9c-x2k1p_raw.tsv",
        ["metric_name", "timestamp", "value", "pod_name", "namespace"],
        [
            [
                "container_memory_working_set_bytes",
                f"2026-03-12 21:3{i}:00.000",
                str(100 + i),
                "cart-7d4b9c-x2k1p",
                NS,
            ]
            for i in range(0, 10)
        ],
    )
    _tsv(
        d / "metrics" / "service_frontend_raw.tsv",
        [
            "metric_name",
            "timestamp",
            "value",
            "service_name",
            "namespace",
            "bucket_le",
            "metric_type",
            "status_code",
        ],
        [
            [
                "traces_span_metrics_calls_total",
                f"2026-03-12 21:3{i}:00.000",
                str(10 * i),
                "frontend",
                NS,
                "",
                "calls",
                code,
            ]
            for i in range(0, 10)
            for code in ("STATUS_CODE_ERROR", "STATUS_CODE_UNSET")
        ],
    )
    return d
