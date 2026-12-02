"""Small builders for synthetic incident.json / evidence.json used by the Tier 0 tests.

Fixtures are written from the public train-variant *descriptions* (what a fault looks like
from outside), never from faults/suite or ground truth.
"""

from __future__ import annotations

import copy
from typing import Any

INC = "inc-0123456789ab"
RUN = "run-0123456789ab"
WINDOW = {"start": "2026-12-02T10:00:00Z", "end": "2026-12-02T10:15:00Z"}
HEAD = "e4d1a9c7b3f20586de71c0a9f4b2e8d613c57a90"
TRACE_ALERTS = {"HighErrorRate", "HighLatencyP95", "DependencyErrorRate"}
_hex = iter(f"{i:012x}" for i in range(1, 10_000))


def ev_id() -> str:
    return f"ev-{next(_hex)}"


def container(
    name: str = "server",
    *,
    restarts: int = 0,
    ready: bool = True,
    waiting: str | None = None,
    last_reason: str | None = None,
    exit_code: int = 137,
    limit: str = "256Mi",
    request: str = "64Mi",
    image: str = "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/x:v0.10.7",
) -> dict[str, Any]:
    state = {"waiting": {"reason": waiting, "message": ""}} if waiting else {"running": {}}
    last = (
        {
            "terminated": {
                "exitCode": exit_code,
                "reason": last_reason,
                "startedAt": "2026-12-02T10:05:00Z",
                "finishedAt": "2026-12-02T10:05:20Z",
            }
        }
        if last_reason
        else {}
    )
    return {
        "name": name,
        "image": image,
        "ready": ready,
        "restart_count": restarts,
        "state": state,
        "last_state": last,
        "resources": {
            "requests": {"cpu": "100m", "memory": request},
            "limits": {"cpu": "300m", "memory": limit},
        },
    }


def pod(
    deploy: str,
    *containers: dict[str, Any],
    suffix: str = "6b7d9c8f5-x2k4q",
    owner_kind: str = "Deployment",
    ready: bool | None = None,
) -> dict[str, Any]:
    cs = list(containers) or [container()]
    is_ready = all(c["ready"] for c in cs) if ready is None else ready
    owner = (
        {"kind": "Deployment", "name": deploy}
        if owner_kind == "Deployment"
        else {"kind": "ReplicaSet", "name": f"{deploy}-{suffix.split('-')[0]}"}
        if owner_kind == "ReplicaSet"
        else None
    )
    return {
        "namespace": "boutique",
        "name": f"{deploy}-{suffix}",
        "owner": owner,
        "phase": "Running",
        "node": "verdict-control-plane",
        "conditions": [
            {
                "type": "Ready",
                "status": "True" if is_ready else "False",
                "reason": None,
                "message": None,
            }
        ],
        "containers": cs,
    }


def alert(
    name: str,
    service: str | None,
    *,
    starts: str = "2026-12-02T10:06:00Z",
    namespace: str = "boutique",
    **labels: str,
) -> dict[str, Any]:
    lab = {"alertname": name, "severity": "warning", "namespace": namespace, **labels}
    if service:
        lab["service"] = service
    return {
        "name": name,
        "severity": "warning",
        "status": "firing",
        "starts_at": starts,
        "ends_at": None,
        "labels": lab,
        "annotations": {},
        "fingerprint": f"{abs(hash((name, service))) % 16**16:016x}",
    }


def event(
    reason: str, pod_name: str, *, type_: str = "Warning", message: str = "", count: int = 3
) -> dict[str, Any]:
    return {
        "ts": "2026-12-02T10:06:30Z",
        "type": type_,
        "reason": reason,
        "object": {"kind": "Pod", "name": pod_name, "namespace": "boutique"},
        "message": message,
        "count": count,
    }


def commit(sha: str, files: list[str], ts: str = "2026-12-02T10:01:00Z") -> dict[str, Any]:
    return {
        "sha": sha,
        "ts": ts,
        "author": "platform-bot",
        "message": "chore: tune",
        "files": files,
    }


def incident(*, pods=(), alerts=(), events=(), commits=(), head: str = HEAD) -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "incident_id": INC,
        "created_at": "2026-12-02T10:15:00.000Z",
        "window": dict(WINDOW),
        "alerts": list(alerts),
        "pods": list(pods),
        "events": list(events),
        "log_pointers": [],
        "trace_pointers": [],
        "recent_commits": list(commits),
        "cluster": {"context": "kind-verdict", "manifests_head": head},
    }


def fact(
    kind: str,
    subject: dict[str, Any],
    *,
    text: str = "",
    value: Any = None,
    score: float | None = None,
) -> dict[str, Any]:
    f = {"evidence_id": ev_id(), "kind": kind, "subject": subject, "text": text, "value": value}
    if score is not None:
        f["score"] = score
    return f


def class_fact(target: str, label: str, score: float, kind: str = "Deployment") -> dict[str, Any]:
    return fact(
        "class.fault_cause",
        {"kind": kind, "name": target, "namespace": "boutique"},
        value={"label": label, "scores": {label: score}},
        score=score,
    )


def log_fact(pod_name: str, text: str, container_name: str = "server") -> dict[str, Any]:
    return fact(
        "log.first_error_line",
        {"kind": "Pod", "name": pod_name, "namespace": "boutique", "container": container_name},
        text=text,
    )


def evidence(*facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "incident_id": INC,
        "run_id": RUN,
        "producer": "sie.mock",
        "created_at": "2026-12-02T10:15:01.000Z",
        "facts": [copy.deepcopy(f) for f in facts],
    }
