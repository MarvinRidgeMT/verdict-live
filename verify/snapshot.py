"""Healthy-baseline snapshot, taken before injection: restart counts, per-service error
ratio, p95 and traffic, and the alerts already firing. Checks compare against it
("no worse than baseline + margin"), and alerts already firing here are not blamed on
the incident.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from verify.checks import error_ratio_query, latency_p95_query, request_rate_query
from verify.config import APP_NAMESPACE
from verify.kube import list_items
from verify.runner import ClusterEnv, iso_ms, utc_now

SNAPSHOT_VERSION = "0.1"


def metrics_now(env: ClusterEnv) -> dict[str, dict[str, float]]:
    return {
        "error_ratio": env.prom.vector(error_ratio_query()),
        "p95_ms": env.prom.vector(latency_p95_query()),
        "rps": env.prom.vector(request_rate_query()),
    }


def take_snapshot(env: ClusterEnv) -> dict[str, Any]:
    pods = list_items(env.kube, "pods", APP_NAMESPACE)
    restarts = {
        f"{p['metadata']['name']}/{cs['name']}": cs.get("restartCount", 0)
        for p in pods
        for cs in p.get("status", {}).get("containerStatuses") or []
    }
    deployments = {
        d["metadata"]["name"]: {
            "replicas": d["spec"].get("replicas", 1),
            "available": d.get("status", {}).get("availableReplicas") or 0,
        }
        for d in list_items(env.kube, "deployments", APP_NAMESPACE)
    }
    firing = sorted(
        a.get("fingerprint", "")
        for a in env.alerts.active_alerts()
        if (a.get("status") or {}).get("state", "active") == "active"
    )
    return {
        "schema_version": SNAPSHOT_VERSION,
        "taken_at": iso_ms(utc_now()),
        "restarts": restarts,
        "deployments": deployments,
        **metrics_now(env),
        "firing_alerts": firing,
    }


def write_snapshot(path: Path, env: ClusterEnv | None = None) -> dict[str, Any]:
    snap = take_snapshot(env or ClusterEnv.live())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
    return snap
