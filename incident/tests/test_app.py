import hashlib
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from incident.app import create_app
from incident.builder import Sources
from incident.config import Settings
from mcp_read.timeutil import iso


def FP(name: str) -> str:  # noqa: N802
    return hashlib.sha256(name.encode()).hexdigest()[:16]


STARTS = iso(datetime.now(UTC) - timedelta(minutes=2))  # one alert instance per fingerprint


def webhook(fp="fp-1", status="firing", name="ContainerOOMKilled", key="g1"):
    return {
        "version": "4",
        "groupKey": key,
        "status": status,
        "receiver": "verdict-incident",
        "groupLabels": {"alertname": name},
        "commonLabels": {},
        "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093",
        "truncatedAlerts": 0,
        "alerts": [
            {
                "status": status,
                "labels": {
                    "alertname": name,
                    "namespace": "boutique",
                    "service": "cartservice",
                    "severity": "warning",
                },
                "annotations": {"summary": "container restarted"},
                "startsAt": STARTS,
                "endsAt": "0001-01-01T00:00:00Z" if status == "firing" else iso(datetime.now(UTC)),
                "generatorURL": "http://prom/graph",
                "fingerprint": FP(fp),
            }
        ],
    }


class Subscriber:
    """A tiny HTTP server recording POSTed bodies; optional delay simulates a slow consumer."""

    def __init__(self, delay_s: float = 0.0):
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                time.sleep(delay_s)
                length = int(self.headers.get("Content-Length", 0))
                outer.bodies.append(json.loads(self.rfile.read(length)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/incidents"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def settings(runs: Path, subscribers=(), token=None) -> Settings:
    return Settings(
        settle_s=0.0,
        poll_s=0.02,
        runs_dir=runs,
        subscribers=tuple(subscribers),
        webhook_token=token,
        notify_timeout_s=1.0,
    )


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def sources(backends):
    return Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)


def index_lines(runs: Path) -> list[dict]:
    path = runs / "incidents.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def test_post_alerts_builds_incident_and_notifies(isolated_runs, sources):
    sub = Subscriber()
    app = create_app(settings(isolated_runs, [sub.url]), sources_factory=lambda: sources)
    with TestClient(app) as client:
        resp = client.post("/alerts", json=webhook())
        assert resp.status_code == 200
        (iid,) = resp.json()["incidents"]
        assert wait_for(lambda: index_lines(isolated_runs))
        assert wait_for(lambda: sub.bodies)
    sub.close()
    (line,) = index_lines(isolated_runs)
    folder = isolated_runs / iid
    assert line["incident_id"] == iid and Path(line["path"]) == folder / "incident.json"
    assert sub.bodies == [{"incident_id": iid, "path": str(folder / "incident.json")}]
    incident = json.loads((folder / "incident.json").read_text())
    assert incident["incident_id"] == iid and incident["pods"]
    assert list((folder / "raw").glob("*.json"))
    build_meta = json.loads((folder / "build.json").read_text())
    assert build_meta["errors"] == {} and build_meta["latency_ms"] >= 0
    runlog = [json.loads(x) for x in (folder / "runlog.jsonl").read_text().splitlines()]
    assert runlog[0]["component"] == "platform" and runlog[0]["tool"] == "incident_build"
    assert runlog[0]["ok"] is True and runlog[0]["incident_id"] == iid


def test_invalid_incident_not_emitted(isolated_runs, sources, monkeypatch):
    import incident.app as app_module

    def broken_build(*args, **kwargs):
        return {"incident_id": "not-an-id"}, {"errors": {}, "latency_ms": 1.0, "counts": {}}

    monkeypatch.setattr(app_module, "build_incident", broken_build)
    sub = Subscriber()
    app = create_app(settings(isolated_runs, [sub.url]), sources_factory=lambda: sources)
    with TestClient(app) as client:
        (iid,) = client.post("/alerts", json=webhook()).json()["incidents"]
        assert wait_for(lambda: (isolated_runs / iid / "incident.invalid.json").exists())
        assert wait_for(lambda: client.get("/incidents").json()[0]["status"] == "invalid")
    sub.close()
    folder = isolated_runs / iid
    assert not (folder / "incident.json").exists()
    assert "incident_id" in (folder / "incident.invalid.error.txt").read_text()
    assert index_lines(isolated_runs) == [] and sub.bodies == []


def test_slow_subscriber_does_not_block(isolated_runs, sources):
    slow = Subscriber(delay_s=3.0)
    app = create_app(settings(isolated_runs, [slow.url]), sources_factory=lambda: sources)
    started = time.monotonic()
    with TestClient(app) as client:
        client.post("/alerts", json=webhook())
        assert wait_for(lambda: index_lines(isolated_runs), timeout=3.0)
        assert client.get("/healthz").status_code == 200
    assert time.monotonic() - started < 3.0
    slow.close()


def test_update_and_resolved_go_to_updates_jsonl(isolated_runs, sources):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        (iid,) = client.post("/alerts", json=webhook()).json()["incidents"]
        assert wait_for(lambda: index_lines(isolated_runs))
        client.post("/alerts", json=webhook(fp="fp-2", name="HighErrorRate"))
        client.post("/alerts", json=webhook(fp="fp-1", status="resolved"))
        client.post("/alerts", json=webhook())  # re-send: duplicate, not recorded
    folder = isolated_runs / iid
    updates = [json.loads(x) for x in (folder / "updates.jsonl").read_text().splitlines()]
    assert [(u["kind"], u["alert"]["fingerprint"]) for u in updates] == [
        ("update", FP("fp-2")),
        ("resolved", FP("fp-1")),
    ]
    status = json.loads((folder / "alerts_status.json").read_text())
    by_fp = {v["fingerprint"]: v for v in status.values()}
    assert by_fp[FP("fp-1")]["status"] == "resolved" and by_fp[FP("fp-2")]["status"] == "firing"
    assert by_fp[FP("fp-2")]["update"] is True
    assert len(index_lines(isolated_runs)) == 1  # no rebuild, no second incident


def test_healthz_and_incidents_list(isolated_runs, sources):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        health = client.get("/healthz").json()
        assert health["ok"] is True and health["settle_s"] == 0.0
        client.post("/alerts", json=webhook())
        assert wait_for(lambda: client.get("/incidents").json()[0]["status"] == "built")
        (item,) = client.get("/incidents").json()
        assert item["alerts"][0]["name"] == "ContainerOOMKilled"


@pytest.mark.parametrize("body", [{"nope": 1}, {"alerts": "x"}, [], {"alerts": [1, 2]}])
def test_rejects_non_webhook_body(isolated_runs, sources, body):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        assert client.post("/alerts", json=body).status_code == 422


def test_rejects_too_many_alerts(isolated_runs, sources):
    body = webhook()
    body["alerts"] = body["alerts"] * 201
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        assert client.post("/alerts", json=body).status_code == 413


def test_webhook_token_required_when_configured(isolated_runs, sources):
    app = create_app(settings(isolated_runs, token="s3cret-token"), sources_factory=lambda: sources)
    with TestClient(app) as client:
        assert client.post("/alerts", json=webhook()).status_code == 401
        bad = client.post("/alerts", json=webhook(), headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401
        good = client.post(
            "/alerts", json=webhook(), headers={"Authorization": "Bearer s3cret-token"}
        )
        assert good.status_code == 200


def test_settings_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("INCIDENT_SETTLE_S", "12")
    monkeypatch.setenv("INCIDENT_SUBSCRIBERS", "http://a:1/x, https://b/y ,ftp://bad")
    s = Settings.from_env()
    assert s.settle_s == 12.0 and s.subscribers == ("http://a:1/x", "https://b/y")


def test_malformed_kubeconfig_degrades_to_empty_pods(tmp_path):
    from incident.app import default_sources_factory

    bad = tmp_path / "reader.kubeconfig"
    bad.write_text("this: is: not: a kubeconfig")
    factory = default_sources_factory(Settings(reader_kubeconfig=bad, runs_dir=tmp_path))
    assert factory().kube is None  # logged, not raised


def test_sources_factory_reads_prometheus_from_verdict_prom_url(tmp_path, monkeypatch):
    from incident.app import default_sources_factory

    monkeypatch.setenv("VERDICT_PROM_URL", "http://prom.example:9091")
    settings = Settings.from_env()
    assert settings.prom_url == "http://prom.example:9091"
    missing = tmp_path / "none.kubeconfig"
    prom = default_sources_factory(Settings(reader_kubeconfig=missing, runs_dir=tmp_path))().prom
    assert prom is not None and prom.base_url == "http://localhost:9090"  # the default


def test_builder_loop_survives_a_failing_due(isolated_runs, sources):
    from incident.grouping import IncidentTracker

    class Flaky(IncidentTracker):
        calls = 0

        def due(self, now=None, limit=None):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("boom")
            return super().due(now, limit)

    app = create_app(
        settings(isolated_runs), tracker=Flaky(settle_s=0), sources_factory=lambda: sources
    )
    with TestClient(app) as client:
        client.post("/alerts", json=webhook())
        assert wait_for(lambda: index_lines(isolated_runs))
