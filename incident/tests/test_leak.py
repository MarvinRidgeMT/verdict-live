import json
import time
from pathlib import Path

from fastapi.testclient import TestClient
from leakscan import scan_folder, scan_text, vocabulary
from test_app import settings, wait_for, webhook

from incident.app import create_app
from incident.builder import Sources

REPO = Path(__file__).resolve().parents[2]


def test_matcher_catches_planted_leaks():
    words = vocabulary(REPO) | {"oom-cart-a"}
    assert scan_text("variant oom-cart-a fired", words) == {"oom-cart-a"}
    assert scan_text('{"family": "oom"}', words) == {"oom"}
    assert "inject" in scan_text("we inject a fault", words)
    assert "bad_probe" in scan_text("label=bad_probe", words)


def test_matcher_ignores_kubernetes_vocabulary():
    words = vocabulary(REPO)
    text = (
        "ContainerOOMKilled reason OOMKilled default-scheduler HighLatencyP95 "
        "p95 latency above threshold kube_pod_container_status_restarts_total"
    )
    assert scan_text(text, words) == set()


def test_incident_folder_has_no_fault_vocabulary(isolated_runs, backends, git_repo):
    """Full pipeline on fixtures whose Git history *does* contain variant ids and family names
    (a faults-only commit and a mixed commit). None of it may reach the incident folder."""
    sources = Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        (iid,) = client.post("/alerts", json=webhook()).json()["incidents"]
        assert wait_for(lambda: (isolated_runs / "incidents.jsonl").exists())
        time.sleep(0.1)
    folder = isolated_runs / iid
    incident = json.loads((folder / "incident.json").read_text())
    assert incident["recent_commits"]  # the history was read
    words = vocabulary(REPO) | {"oom-cart-a"}
    assert scan_folder(folder, words) == {}
    assert iid not in "".join(words)
