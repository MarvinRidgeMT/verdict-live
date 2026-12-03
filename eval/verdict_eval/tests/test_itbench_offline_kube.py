from datetime import UTC, datetime

import pytest
from itbench_fixtures import CART_POD, FE_POD, NS, OLD_POD
from verdict_eval.itbench.offline_kube import SnapshotKube
from verdict_eval.itbench.snapshot import Snapshot

from mcp_read import kube as k
from mcp_read import tools as t
from mcp_read.timeutil import frozen_clock


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    """The snapshot, with the clock frozen at its end as every real caller does."""
    s = Snapshot.open(itbench_scenario, tmp_path / "cache")
    with frozen_clock(s.end):
        yield s


@pytest.fixture
def kube(snap):
    return SnapshotKube(snap)


def test_list_pods_only_current_latest_version(kube):
    pods = {p["metadata"]["name"]: p for p in kube.list_objects("Pod", NS)}
    assert set(pods) == {CART_POD, FE_POD}  # OLD_POD was gone by the last pull round
    restarts = pods[CART_POD]["status"]["containerStatuses"][0]["restartCount"]
    assert restarts == 4


def test_list_is_per_namespace(kube):
    assert {p["metadata"]["name"] for p in kube.list_objects("Pod", "kube-system")} == {
        f"coredns-{i}" for i in range(4)
    }
    assert kube.list_objects("Pod", "nope") == []


def test_get_object(kube):
    dep = kube.get_object("Deployment", "cart", NS)
    assert dep["status"] == {"availableReplicas": 0}


def test_get_deleted_object_says_last_seen(kube):
    with pytest.raises(LookupError, match="last seen 2026-03-12T21:31"):
        kube.get_object("Pod", OLD_POD, NS)


def test_get_unknown_object(kube):
    with pytest.raises(LookupError, match="not found"):
        kube.get_object("ConfigMap", "nope", NS)


def test_secrets_refused(kube):
    with pytest.raises(PermissionError):
        kube.list_objects("Secret", NS)
    with pytest.raises(PermissionError):
        kube.get_object("Secret", "db-pass", NS)


def test_events_shape_feeds_normalize_events(kube):
    events = k.normalize_events(kube.list_objects("Event", NS))
    backoff = [e for e in events if e["reason"] == "BackOff"]
    assert len(backoff) == 1
    assert backoff[0]["object"] == {"kind": "Pod", "name": CART_POD, "namespace": NS}
    # The newest version (MODIFIED, count 5), not ADDED + MODIFIED summed to 8.
    assert backoff[0]["count"] == 5
    assert backoff[0]["type"] == "Warning"
    assert backoff[0]["ts"] == "2026-03-12T21:37:30.000Z"


def test_events_deleted_before_the_window_are_gone_teardown_is_ignored(kube):
    # Killing was deleted at 21:25, before the window opened (21:30): gone. BackOff was
    # deleted at 21:38:50 in the end-of-capture teardown: still shown, as during the incident.
    events = k.normalize_events(kube.list_objects("Event", NS))
    assert [e["reason"] for e in events] == ["Scheduled", "BackOff"]


def test_pod_logs_tail_and_since(kube):
    # "Now" is 21:39 (telemetry end); the last 5 minutes hold lines 5..8 (21:35..21:38).
    text = kube.pod_logs(NS, CART_POD, "main", 300, 2, False, 2_000_000)
    lines = text.splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("cart line 7")
    assert "ERROR" in lines[0]
    assert lines[1].endswith("cart line 8")


def test_pod_logs_keep_multiline_bodies(kube):
    text = kube.pod_logs(NS, FE_POD, None, 3600, 100, False, 2_000_000)
    assert "fe says\nsecond line" in text


def test_pod_logs_limit_bytes_keeps_newest(kube):
    text = kube.pod_logs(NS, CART_POD, None, 3600, 100, False, 40)
    assert len(text.encode()) <= 40
    assert text.endswith("cart line 8")


def test_previous_logs_explained(kube):
    with pytest.raises(RuntimeError, match="previous"):
        kube.pod_logs(NS, CART_POD, None, 300, 10, True, 2_000_000)


def test_list_pods_tool_through_verdict_read(kube, snap):
    b = t.Backends(kube=kube, prom=None, jaeger=None, git=None, default_namespace=NS)
    with frozen_clock(snap.end):
        out = t.list_pods(b, NS)
    assert "CrashLoopBackOff" in out
    assert OLD_POD not in out
    assert abs((snap.end - datetime(2026, 3, 12, 21, 39, tzinfo=UTC)).total_seconds()) < 0.001


def test_get_events_tool_window_uses_snapshot_clock(kube, snap):
    b = t.Backends(kube=kube, prom=None, jaeger=None, git=None, default_namespace=NS)
    with frozen_clock(snap.end):
        out = t.get_events(b, NS, 10, None)
    assert "BackOff" in out
    assert "old event" not in out  # 21:10 is outside the last 10 minutes


def test_reads_that_depend_on_now_refuse_an_unfrozen_clock(itbench_scenario, tmp_path):
    # Without the frozen clock, "the last N minutes" would be relative to today: empty answers
    # that look like evidence of absence. Fail loudly instead.
    kube = SnapshotKube(Snapshot.open(itbench_scenario, tmp_path / "cache"))
    for call in (lambda: kube.list_objects("Pod", NS), lambda: kube.list_objects("Event", NS)):
        with pytest.raises(RuntimeError, match="frozen_clock"):
            call()


def test_kind_absent_from_the_last_round_is_gone(itbench_scenario, tmp_path):
    # Staleness is measured against the newest pull round of any kind, so a kind whose every
    # object vanished doesn't keep its own last round as "current".
    snap = Snapshot.open(itbench_scenario, tmp_path / "cache")
    with frozen_clock(snap.end):
        kube = SnapshotKube(snap)
        newest = kube._newest_round()
        assert newest == pytest.approx(snap.end.timestamp(), abs=1)
        rows = snap.query("SELECT DISTINCT kind FROM objects")
        assert {r["kind"] for r in rows} >= {"Pod", "Deployment"}


def test_log_note_only_for_multi_container_pods(kube):
    # OTel log records don't say which container wrote them; the tool names one container.
    assert "all containers" in kube.log_note(NS, FE_POD)
    assert kube.log_note(NS, CART_POD) is None
    assert "all containers" not in kube.pod_logs(NS, FE_POD, "main", 3600, 100, False, 10**6)


def test_mixed_container_note_survives_grep_and_tail(snap):
    from verdict_eval.itbench.offline_server import offline_backends

    b = offline_backends(snap)
    out = t.get_logs(b, FE_POD, "main", 60, 1, False, "fe says", NS)
    assert out.rstrip().endswith("which container wrote each line)")
    assert "fe says" in out
    single = t.get_logs(b, CART_POD, "main", 60, 5, False, "cart", NS)
    assert "all containers" not in single
