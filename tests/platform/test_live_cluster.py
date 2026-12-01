"""Live checks against the kind-verdict cluster (make test-live / RUN_LIVE=1)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from verdict_common.cluster import cluster_lock

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
ECHO_PORT = 9095
ALERT_DEADLINE_S = 90
AUDIT_DEADLINE_S = 20


def _alertmanager_port() -> int:
    """Host port published for Alertmanager's NodePort 30093 (default 9093)."""
    out = subprocess.run(
        ["docker", "port", "verdict-control-plane", "30093/tcp"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    port = out.splitlines()[0].rsplit(":", 1)[-1] if out else ""
    return int(port) if port.isdigit() else 9093


def _audit_log() -> Path:
    if os.environ.get("VERDICT_AUDIT_DIR"):
        return Path(os.environ["VERDICT_AUDIT_DIR"]) / "kube-apiserver-audit.log"
    common = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(common).parent / "platform" / "audit" / "kube-apiserver-audit.log"


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_make_status_passes() -> None:
    result = subprocess.run(["scripts/status.sh"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_synthetic_alert_reaches_echo_receiver_within_90s(tmp_path: Path) -> None:
    if _port_in_use(ECHO_PORT):
        pytest.fail(f"port {ECHO_PORT} is busy; stop the running receiver first")
    receiver = subprocess.Popen(
        [sys.executable, "scripts/echo-receiver.py", "--out", str(tmp_path)], cwd=ROOT
    )
    try:
        alertname = f"VerdictSyntheticCheck{uuid.uuid4().hex[:8]}"
        now = datetime.now(UTC)
        alert = [
            {
                "labels": {
                    "alertname": alertname,
                    "severity": "info",
                    "namespace": "verdict-test",
                    "service": "synthetic",
                },
                "annotations": {"summary": "Synthetic alert posted by test_live_cluster.py."},
                "startsAt": now.isoformat(),
                "endsAt": (now + timedelta(minutes=3)).isoformat(),
            }
        ]
        am = _alertmanager_port()
        request = urllib.request.Request(
            f"http://127.0.0.1:{am}/api/v2/alerts",
            data=json.dumps(alert).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with cluster_lock("test_live_cluster synthetic alert"):
            with urllib.request.urlopen(request, timeout=10) as response:
                assert response.status == 200

        deadline = time.monotonic() + ALERT_DEADLINE_S
        while time.monotonic() < deadline:
            if any(alertname in p.read_text() for p in tmp_path.glob("*.json")):
                return
            time.sleep(2)
        pytest.fail(f"{alertname} did not reach the echo receiver within {ALERT_DEADLINE_S}s")
    finally:
        receiver.terminate()
        receiver.wait(timeout=10)


def test_audit_entry_after_annotate() -> None:
    log = _audit_log()
    assert log.exists(), f"no audit log at {log}"
    marker = f"t{uuid.uuid4().hex[:10]}"
    t0 = (datetime.now(UTC) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")
    kubectl = ["kubectl", "--context", "kind-verdict"]
    with cluster_lock("test_live_cluster audit annotate"):
        subprocess.run(
            [
                *kubectl,
                "annotate",
                "namespace",
                "boutique",
                f"verdict/live-check={marker}",
                "--overwrite",
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [*kubectl, "annotate", "namespace", "boutique", "verdict/live-check-"],
            check=True,
            capture_output=True,
        )

    deadline = time.monotonic() + AUDIT_DEADLINE_S
    while time.monotonic() < deadline:
        for line in log.read_text(errors="replace").splitlines()[-2000:]:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            ref = entry.get("objectRef", {})
            if (
                entry.get("verb") == "patch"
                and ref.get("resource") == "namespaces"
                and ref.get("name") == "boutique"
                and entry.get("stageTimestamp", "") >= t0
            ):
                assert entry["user"]["username"], entry
                return
        time.sleep(1)
    pytest.fail(f"no audit entry for the annotate within {AUDIT_DEADLINE_S}s in {log}")
