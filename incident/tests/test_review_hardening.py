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
    assert "https://abhinav.example " in record.getMessage()  # scheme and host only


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


# == independent re-review (N3, N5, N6, N7, partial traces) =====================================


def test_receiver_refuses_an_unsafe_reader_kubeconfig(tmp_path, monkeypatch, caplog):
    import incident.app as app_module
    from incident.config import Settings
    from mcp_read.selfcheck import UnsafeConfiguration

    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("apiVersion: v1\n")

    def unsafe(path, namespaces=("boutique",)):
        raise UnsafeConfiguration("it can patch deployments.apps in namespace boutique")

    monkeypatch.setattr(app_module, "self_check", unsafe)
    factory = app_module.default_sources_factory(Settings(reader_kubeconfig=cfg))
    with caplog.at_level(logging.ERROR, logger="incident"):
        assert factory().kube is None
    assert "not read-only" in caplog.text or "patch deployments.apps" in caplog.text


@pytest.mark.parametrize("url", ["http://h:abc/", "http://[::1]:9000/x/tok123", "notaurl"])
def test_notify_redaction_never_crashes_and_drops_paths(monkeypatch, caplog, url):
    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: FakeResponse(204))
    with caplog.at_level(logging.INFO, logger="incident"):
        for th in notify.notify("inc-0123456789ab", "/p", (url,)):
            th.join()
    assert "tok123" not in caplog.text and "Traceback" not in caplog.text
    assert "inc-0123456789ab" in caplog.text


def test_deeply_nested_body_is_422_not_500(isolated_runs, sources):
    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        resp = client.post(
            "/alerts", content=b"[" * 200_000, headers={"content-type": "application/json"}
        )
        assert resp.status_code == 422


def test_bad_strategy_id_does_not_half_register_a_batch(isolated_runs, sources):
    calls = []

    class FlakyStrategy(GroupKeyStrategy):
        def assign(self, alert, registry, now):
            calls.append(alert)
            return "inc-0123456789ab" if len(calls) == 1 else "../escape"

    set_strategy(FlakyStrategy())
    try:
        app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
        set_strategy(FlakyStrategy())
        body = webhook()
        body["alerts"].append({**body["alerts"][0], "fingerprint": "b" * 16})
        with TestClient(app) as client:
            resp = client.post("/alerts", json=body)
            assert resp.status_code == 200
            assert resp.json()["actions"] == ["created", "ignored"]
    finally:
        set_strategy(GroupKeyStrategy())


def test_trace_deadline_keeps_partial_pointers(sources, monkeypatch):
    ticks = iter([0.0] * 6 + [10_000.0] * 1000)
    monkeypatch.setattr(builder.time, "monotonic", lambda: next(ticks))
    alert = normalize_alert(
        {
            "status": "firing",
            "labels": {"alertname": "X", "namespace": "boutique", "service": "cartservice"},
            "startsAt": "2026-11-30T12:00:00Z",
        }
    )
    pointers, dropped, partial = builder._collect_traces(
        sources.jaeger,
        {"cartservice", "frontend", "checkoutservice"},
        now_utc().replace(year=2026),
        now_utc(),
        out_of_time=lambda: True,
    )
    assert partial and isinstance(pointers, list) and dropped == 0
    del alert


# -- requests.md (P11): /healthz says where this receiver writes ---------------------------------


def test_healthz_reports_absolute_runs_dir(isolated_runs, sources):
    from pathlib import Path

    app = create_app(settings(isolated_runs), sources_factory=lambda: sources)
    with TestClient(app) as client:
        runs = client.get("/healthz").json()["runs_dir"]
    assert Path(runs).is_absolute() and Path(runs) == isolated_runs.resolve()


# == Codex round 2 (incident) ====================================================================


def test_due_respects_capacity_and_freezes_on_time():
    from datetime import timedelta

    from incident.grouping import READY, IncidentTracker

    tracker = IncidentTracker(settle_s=0)
    t0 = now_utc()
    for i in range(5):
        tracker.ingest(webhook(fp=f"fp-{i}", key=f"g{i}"), now=t0 + timedelta(seconds=i))
    later = t0 + timedelta(minutes=1)
    assert len(tracker.due(later, limit=2)) == 2
    waiting = [s for s in tracker.registry.recent() if s.status == READY]
    assert len(waiting) == 3 and all(s.frozen_at == later and s.snapshot for s in waiting)
    # A waiting incident is frozen: a new alert in its group is an update, not a merge.
    key = waiting[0].group_key
    (change,) = tracker.ingest(webhook(fp="late", key=key), now=later + timedelta(seconds=1))
    assert change.action == "update"
    assert len(tracker.due(later, limit=0)) == 0
    assert len(tracker.due(later, limit=10)) == 3


def test_requeue_returns_an_incident_to_ready():
    from datetime import timedelta

    from incident.grouping import BUILDING, READY, IncidentTracker

    tracker = IncidentTracker(settle_s=0)
    t0 = now_utc()
    tracker.ingest(webhook(), now=t0)
    (state,) = tracker.due(t0 + timedelta(seconds=1), limit=1)
    assert state.status == BUILDING
    tracker.requeue(state)
    assert state.status == READY
    assert tracker.due(t0 + timedelta(seconds=2), limit=1) == [state]


def test_partial_pods_and_events_are_reported(sources):
    flags = {"n": 0}

    def out_of_time():
        flags["n"] += 1
        return flags["n"] > 1  # first namespace ok, then out of time

    pods, _, partial = builder._collect_pods(
        sources.kube, ["boutique", "other"], set(), now_utc(), out_of_time
    )
    assert partial and pods
    flags["n"] = 0
    events, partial = builder._collect_events(
        sources.kube, ["boutique", "other"], now_utc().replace(year=2000), out_of_time
    )
    assert partial


def test_git_head_survives_the_build_deadline(sources, monkeypatch):
    monkeypatch.setattr(builder, "BUILD_DEADLINE_S", 0.0)
    alert = normalize_alert(
        {"status": "firing", "labels": {"alertname": "X"}, "startsAt": "2026-11-30T12:00:00Z"}
    )
    incident, meta = build_incident("inc-0123456789ab", [alert], sources, now_utc())
    assert incident["cluster"]["manifests_head"]
    assert builder.validate_incident(incident) == []


@pytest.mark.parametrize("value", ["nan", "inf", "-5", "1e12"])
def test_float_settings_must_be_sane(monkeypatch, value):
    from incident.config import Settings

    monkeypatch.setenv("INCIDENT_SETTLE_S", value)
    monkeypatch.setenv("INCIDENT_UPDATE_WINDOW_S", value)
    s = Settings.from_env()
    assert s.settle_s == 30.0 and s.update_window_s == 600.0


def test_failed_submit_requeues_the_whole_unsubmitted_batch(isolated_runs, sources, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import incident.app as app_module
    from incident.grouping import BUILDING

    class FailOnce(ThreadPoolExecutor):
        failed = False

        def submit(self, *a, **k):
            if not FailOnce.failed:
                FailOnce.failed = True
                raise RuntimeError("pool hiccup")
            return super().submit(*a, **k)

    monkeypatch.setattr(app_module, "ThreadPoolExecutor", FailOnce)
    s = settings(isolated_runs)
    app = create_app(s, sources_factory=lambda: sources)
    with TestClient(app) as client:
        for i in range(2):
            client.post("/alerts", json=webhook(fp=f"fp-{i}", key=f"g{i}"))
        assert wait_for(lambda: len(index_lines(isolated_runs)) == 2, timeout=10)
        views = client.get("/incidents").json()
    assert FailOnce.failed and not [v for v in views if v["status"] == BUILDING]
