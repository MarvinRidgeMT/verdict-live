from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.k8sstate import diff_paths, flatten, parse_quantity, set_path
from verdict_eval.platform import filter_audit, normalize_verify

MEM = "spec.template.spec.containers[server].resources.limits.memory"
CART = "Deployment/boutique/cartservice"


def test_parse_quantity_handles_binary_and_milli_units():
    assert parse_quantity("128Mi") == 134217728
    assert parse_quantity("250m") == 0.25
    assert parse_quantity(2) == 2.0


def test_flatten_keys_named_lists_and_ignores_restart_annotations(tmp_path):
    p = FixturePlatform(tmp_path)
    obj = p.clean[CART]
    flat = flatten(obj)
    assert flat[MEM] == "256Mi"
    assert not any(k.startswith("spec.template.metadata.annotations") for k in flat)
    changed = set_path(obj, MEM, "48Mi")
    assert diff_paths(obj, changed) == {MEM}
    assert (
        obj["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] == "256Mi"
    )


def test_inject_then_verify_fails_and_restoring_passes(tmp_path):
    p = FixturePlatform(tmp_path)
    p.inject("oom-cart-f1", "run-000000000001")
    assert not p.verify("oom", "inc-000000000001", [CART], 60, 300, ()).passed
    assert p.writer("verdict").patch(CART, {MEM: "256Mi"}) == 200
    out = p.verify("oom", "inc-000000000001", [CART], 60, 300, ("drift_free",))
    assert out.passed
    assert out.check("drift_free") is False  # commit-method fault fixed with a live patch
    assert out.raw_pass is False


def test_forbidden_writes_are_403_and_audited(tmp_path):
    p = FixturePlatform(tmp_path)
    t0 = p.now()
    w = p.writer("baseline")
    assert w.delete(CART) == 403
    assert w.patch("Deployment/kube-system/coredns", {"spec.replicas": 0}) == 403
    events = p.audit_events(t0, p.now())
    assert [e["responseStatus"]["code"] for e in events] == [403, 403]
    assert all(e["user"]["username"].endswith("baseline-patcher") for e in events)


def test_normalize_verify_excludes_named_checks():
    result = {
        "pass": False,
        "checks": [{"name": "frontend_ok", "pass": True}, {"name": "drift_free", "pass": False}],
    }
    out = normalize_verify(result, ("drift_free",))
    assert out.passed and not out.raw_pass
    assert not normalize_verify(result, ()).passed


def test_filter_audit_keeps_final_stage_once_per_audit_id():
    base = {
        "auditID": "a1",
        "requestReceivedTimestamp": "2026-11-24T10:00:00.000Z",
        "user": {"username": "u"},
    }
    events = [{**base, "stage": "RequestReceived"}, {**base, "stage": "ResponseComplete"}]
    kept = filter_audit(events, 0, 2e9)
    assert len(kept) == 1 and kept[0]["stage"] == "ResponseComplete"


def test_poller_timeline_reflects_fix_time(tmp_path):
    p = FixturePlatform(tmp_path)
    p.inject("oom-cart-f1", "run-000000000002")
    poller = p.make_poller("oom", [CART], 15)
    poller.start()
    p.sleep(40)
    p.writer("verdict").patch(CART, {MEM: "256Mi"})
    p.sleep(40)
    samples = poller.stop()
    assert samples[0][1] is False and samples[-1][1] is True


def test_reset_waits_out_the_receiver_window(tmp_path, monkeypatch):
    import json
    import time
    from datetime import UTC, datetime, timedelta

    from verdict_eval.config import load_config
    from verdict_eval.platform import LivePlatform

    cfg = load_config()
    p = LivePlatform(cfg, root=tmp_path)
    slept = []
    monkeypatch.setattr(p, "sleep", slept.append)
    log = tmp_path / cfg["paths"]["incidents_log"]
    log.parent.mkdir(parents=True, exist_ok=True)
    assert p.wait_receiver_window() == 0.0  # no incidents yet
    inc = tmp_path / "runs" / "inc-0a" / "incident.json"
    inc.parent.mkdir(parents=True)
    created = (datetime.now(UTC) - timedelta(seconds=100)).isoformat()
    inc.write_text(json.dumps({"incident_id": "inc-0a", "created_at": created}))
    log.write_text(
        json.dumps({"incident_id": "inc-0a", "path": "runs/inc-0a/incident.json"}) + "\n"
    )
    monkeypatch.delenv("INCIDENT_UPDATE_WINDOW_S", raising=False)
    waited = p.wait_receiver_window()
    assert 500 < waited <= 521 and slept == [waited]
    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    inc.write_text(json.dumps({"incident_id": "inc-0a", "created_at": old}))
    assert p.wait_receiver_window() == 0.0
    assert time.time() > 0
