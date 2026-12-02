"""Live round-trip: inject an OOM train variant -> incident.json -> every MCP tool -> leak scan.

Needs: the kind-verdict cluster (make status green), P2's ``faults`` package, P3's
``.secrets/reader.kubeconfig``, and the incident receiver on :9095 with Alertmanager pointed at it
(``make incident-receiver-bg``). Run with ``RUN_LIVE=1 uv run pytest -m live incident/tests``.

Locking: ``faults.inject`` / ``faults.clear`` take the cluster lock themselves (P2 spec, Step 7);
taking it here as well would deadlock on the same flock file, so this test doesn't.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
import requests
import yaml
from leakscan import scan_folder, scan_text, vocabulary

from incident.builder import validate_incident
from mcp_read import tools as t
from mcp_read.paths import REPO_ROOT
from mcp_read.server import backends_from_env
from verdict_common.ids import new_id

pytestmark = pytest.mark.live
RECEIVER = os.environ.get("INCIDENT_RECEIVER_URL", "http://127.0.0.1:9095")
SETTLE_S = float(os.environ.get("INCIDENT_SETTLE_S", 30))
# The receiver is a separate process writing the checkout's runs/. Read at import, before the
# autouse `isolated_runs` fixture points VERDICT_RUNS_DIR at the test's tmp dir (Sid, machine C).
RECEIVER_RUNS = Path(os.environ.get("VERDICT_RUNS_DIR") or REPO_ROOT / "runs")


def oom_train_variant() -> dict:
    for spec in sorted((REPO_ROOT / "faults" / "suite" / "train").glob("*.yaml")):
        doc = yaml.safe_load(spec.read_text())
        if doc.get("family") == "oom":
            return doc
    pytest.skip("no OOM train variant in faults/suite/train (P2 not merged)")


def new_incidents_since(t0: float) -> list[dict]:
    index = RECEIVER_RUNS / "incidents.jsonl"
    if not index.exists():
        return []
    lines = [json.loads(x) for x in index.read_text().splitlines()]
    return [x for x in lines if Path(x["path"]).stat().st_mtime >= t0]


def test_live_oom_round_trip():
    faults = pytest.importorskip("faults")
    try:
        healthy = requests.get(f"{RECEIVER}/healthz", timeout=3).json()["ok"]
    except requests.RequestException:
        pytest.skip(f"no incident receiver at {RECEIVER}: run make incident-receiver-bg first")
    assert healthy
    variant = oom_train_variant()
    run_id = new_id("run")
    t0 = time.time()
    faults.inject(variant["id"], run_id)
    try:
        deadline = t0 + variant.get("timeout_s", 600) + SETTLE_S + 60
        found: list[dict] = []
        while time.time() < deadline and not found:
            found = new_incidents_since(t0)
            time.sleep(5)
        assert found, "no incident within time-to-alert + settle + 60s"
        path = Path(found[0]["path"])
        incident = json.loads(path.read_text())
        assert validate_incident(incident) == []
        oom = [
            p
            for p in incident["pods"]
            for c in p["containers"]
            if c["last_state"].get("terminated", {}).get("reason") == "OOMKilled"
        ]
        assert oom, "no pod with lastState.terminated.reason == OOMKilled"
        pod = oom[0]

        b = backends_from_env()  # reader kubeconfig + can-i self-check
        sha = incident["recent_commits"][0]["sha"] if incident["recent_commits"] else None
        outputs = {
            "list_pods": t.list_pods(b, pod["namespace"]),
            "get_resource": t.get_resource(b, "Pod", pod["name"], pod["namespace"]),
            "get_events": t.get_events(b, pod["namespace"], 30, pod["name"]),
            "get_logs": t.get_logs(b, pod["name"], None, 30, 50, True, None, pod["namespace"]),
            "prom_query": t.prom_query(
                b, f'sum(kube_pod_container_status_restarts_total{{pod="{pod["name"]}"}})', 30, 30
            ),
            "prom_instant": t.prom_instant(b, "sum(traces_span_metrics_calls_total)"),
            "jaeger_search": t.jaeger_search(b, "frontend", False, 30, 5),
            "git_log": t.git_log(b, "platform/manifests", 240, 10),
            "git_diff_live": t.git_diff_live(
                b, "Deployment", pod["owner"]["name"], pod["namespace"]
            ),
        }
        if sha:
            outputs["git_show"] = t.git_show(b, sha, None)
        if incident["trace_pointers"]:
            outputs["jaeger_trace"] = t.jaeger_trace(b, incident["trace_pointers"][0]["trace_id"])
        for name, out in outputs.items():
            assert out and not out.startswith("error"), (name, out[:300])

        words = vocabulary(REPO_ROOT) | {variant["id"]}
        assert scan_folder(path.parent, words) == {}
        # Same vocabulary for what the agent sees through the tools.
        assert scan_text("\n".join(outputs.values()), words) == set()
        build = json.loads((path.parent / "build.json").read_text())
        print(f"incident {incident['incident_id']} build latency {build['latency_ms']} ms")
    finally:
        faults.clear(run_id)
