"""Fixes from the Codex review of PR #12 (round 1), incident side."""

import logging
import time

import pytest
from fastapi.testclient import TestClient
from test_app import index_lines, settings, wait_for, webhook

from incident import builder, grouping, notify, store
from incident.app import create_app
from incident.builder import Sources, build_incident
from incident.grouping import GroupKeyStrategy, normalize_alert, set_strategy
from mcp_read.timeutil import now_utc


@pytest.fixture
def sources(backends):
    return Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)


# -- incident ids become paths: validate at the hook and at the store ----------------------------


class EscapingStrategy:
    def assign(self, alert, registry, now):
        return "../../etc"


def test_strategy_must_return_an_opaque_incident_id():
    set_strategy(EscapingStrategy())
    try:
        with pytest.raises(ValueError, match="invalid incident id"):
            grouping.assign({"group_key": "g", "fingerprint": "a1b2c3d4e5f60718"})
    finally:
        set_strategy(GroupKeyStrategy())


@pytest.mark.parametrize("iid", ["../x", "inc-../../x", "/abs", "inc-0123456789ab/../../x", "x"])
def test_store_refuses_ids_that_are_not_opaque(tmp_path, iid):
    with pytest.raises(ValueError):
        store.incident_dir(tmp_path, iid)


def test_store_accepts_a_real_id(tmp_path):
    assert store.incident_dir(tmp_path, "inc-0123456789ab") == tmp_path / "inc-0123456789ab"


# -- webhook validation --------------------------------------------------------------------------


def _bad(**alert_over):
    body = webhook()
    body["alerts"][0].update(alert_over)
    return body


@pytest.mark.parametrize(
    "body",
    [
        {"alerts": 1},
        {"alerts": "x" * 10},
        _bad(startsAt="yesterday"),
        _bad(endsAt="not a time"),
        _bad(status="exploded"),
        _bad(labels={"alertname": 5}),
    ],
)
def test_malformed_webhooks_get_422(isolated_runs, sources, body):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        assert client.post("/alerts", json=body).status_code == 422


def test_oversized_body_gets_413_before_parsing(isolated_runs, sources):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    big = b'{"alerts": [' + b" " * (2 * 1024 * 1024) + b"]}"
    with TestClient(app) as client:
        resp = client.post("/alerts", content=big, headers={"content-type": "application/json"})
        assert resp.status_code == 413


# -- duplicates are not persisted ----------------------------------------------------------------


def test_resent_notifications_do_not_write_raw_copies(isolated_runs, sources):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        (iid,) = client.post("/alerts", json=webhook()).json()["incidents"]
        assert wait_for(lambda: index_lines(isolated_runs))
        for _ in range(3):
            resp = client.post("/alerts", json=webhook())
            assert resp.json()["actions"] == ["duplicate"] and resp.json()["incidents"] == []
    assert len(list((isolated_runs / iid / "raw").glob("*.json"))) == 1
    assert not (isolated_runs / "_receiver" / "unmatched").exists()


# -- notify: status codes and redacted URLs ------------------------------------------------------


class FakeResponse:
    def __init__(self, code):
        self.status_code = code


@pytest.mark.parametrize("code", [404, 500])
def test_non_2xx_subscriber_is_a_failure_and_url_is_redacted(monkeypatch, caplog, code):
    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: FakeResponse(code))
    url = "https://user:hunter2@abhinav.example:8443/hook?token=s3cret"
    with caplog.at_level(logging.INFO, logger="incident"):
        for th in notify.notify("inc-0123456789ab", "/runs/x/incident.json", (url,)):
            th.join()
    (record,) = [r for r in caplog.records if "inc-0123456789ab" in r.getMessage()]
    assert record.levelno == logging.WARNING and f"HTTP {code}" in record.getMessage()
    assert "hunter2" not in caplog.text and "s3cret" not in caplog.text
    assert "https://abhinav.example:8443/hook" in record.getMessage()


# -- build caps and deadline ---------------------------------------------------------------------


def test_build_caps_namespaces(sources):
    alerts = [
        normalize_alert(
            {
                "status": "firing",
                "labels": {"alertname": "X", "namespace": f"ns{i:02d}"},
                "startsAt": "2026-11-30T12:00:00Z",
                "fingerprint": f"{i:016x}",
            }
        )
        for i in range(40)
    ]
    _, meta = build_incident("inc-0123456789ab", alerts, sources, now_utc())
    assert len(meta["namespaces"]) == builder.MAX_NAMESPACES


def test_build_deadline_skips_remaining_sections(sources, monkeypatch):
    monkeypatch.setattr(builder, "BUILD_DEADLINE_S", 0.0)
    alert = normalize_alert(
        {"status": "firing", "labels": {"alertname": "X"}, "startsAt": "2026-11-30T12:00:00Z"}
    )
    started = time.monotonic()
    incident, meta = build_incident("inc-0123456789ab", [alert], sources, now_utc())
    assert time.monotonic() - started < 2
    assert "deadline" in meta["errors"].get("trace_pointers", "")
    assert incident["trace_pointers"] == []
