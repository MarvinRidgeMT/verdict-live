import hashlib
import re
from datetime import UTC, datetime, timedelta

import pytest

from incident import grouping as g

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def FP(name: str) -> str:  # noqa: N802 - reads like a constant in assertions
    """A 16-hex Alertmanager-style fingerprint for a readable test name."""
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def raw_alert(
    name="ContainerOOMKilled",
    fp="fp1",
    status="firing",
    starts=T0,
    namespace="boutique",
    service="cartservice",
):
    labels = {"alertname": name, "severity": "warning", "service": service}
    if namespace:
        labels["namespace"] = namespace
    return {
        "status": status,
        "labels": labels,
        "annotations": {"summary": f"{service} container restarted after being killed"},
        "startsAt": starts.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "endsAt": "0001-01-01T00:00:00Z"
        if status == "firing"
        else (starts + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fingerprint": FP(fp),
        "generatorURL": "http://prom/graph",
    }


def payload(*alerts, key='{}:{alertname="ContainerOOMKilled", namespace="boutique"}'):
    return {
        "version": "4",
        "groupKey": key,
        "status": "firing",
        "receiver": "verdict-incident",
        "alerts": list(alerts),
    }


@pytest.fixture(autouse=True)
def default_strategy():
    g.set_strategy(g.GroupKeyStrategy())
    yield
    g.set_strategy(g.GroupKeyStrategy())


def test_normalize_alert_fields_and_zero_endsat():
    a = g.normalize_alert(raw_alert())
    assert a["name"] == "ContainerOOMKilled" and a["severity"] == "warning"
    assert a["status"] == "firing" and a["ends_at"] is None
    assert a["starts_at"] == "2026-11-30T12:00:00.000Z" and a["fingerprint"] == FP("fp1")
    resolved = g.normalize_alert(raw_alert(status="resolved"))
    assert resolved["ends_at"] == "2026-11-30T12:05:00.000Z"


def test_same_group_within_settle_is_one_incident():
    tr = g.IncidentTracker(settle_s=30)
    c1 = tr.ingest(payload(raw_alert(fp="a")), now=T0)
    c2 = tr.ingest(payload(raw_alert(name="HighErrorRate", fp="b")), now=T0 + timedelta(seconds=20))
    assert c1[0].action == "created" and c2[0].action == "merged"
    assert c1[0].incident_id == c2[0].incident_id
    assert re.fullmatch(r"inc-[0-9a-f]{12}", c1[0].incident_id)


def test_due_only_after_settle_and_freezes_once():
    tr = g.IncidentTracker(settle_s=30)
    tr.ingest(payload(raw_alert()), now=T0)
    assert tr.due(T0 + timedelta(seconds=29)) == []
    (state,) = tr.due(T0 + timedelta(seconds=30))
    assert state.status == g.BUILDING and state.frozen_at == T0 + timedelta(seconds=30)
    assert tr.due(T0 + timedelta(seconds=60)) == []


def test_different_group_keys_are_separate():
    tr = g.IncidentTracker()
    a = tr.ingest(payload(raw_alert(fp="a"), key="k1"), now=T0)[0]
    b = tr.ingest(payload(raw_alert(fp="b"), key="k2"), now=T0)[0]
    assert a.incident_id != b.incident_id


def status_of(tr, iid, name):
    (alert,) = [a for a in tr.registry.get(iid).alerts.values() if a["fingerprint"] == FP(name)]
    return alert["status"]


def frozen_tracker():
    tr = g.IncidentTracker(settle_s=30)
    first = tr.ingest(payload(raw_alert(fp="a")), now=T0)[0]
    tr.due(T0 + timedelta(seconds=30))
    return tr, first.incident_id


def test_firing_after_freeze_within_10min_is_update_not_in_snapshot():
    tr, iid = frozen_tracker()
    (c,) = tr.ingest(
        payload(raw_alert(name="HighErrorRate", fp="b")), now=T0 + timedelta(minutes=5)
    )
    assert (c.incident_id, c.action) == (iid, "update")
    state = tr.registry.get(iid)
    assert [a["fingerprint"] for a in tr.snapshot_alerts(state)] == [FP("a")]


def test_new_alert_after_10min_is_new_incident():
    tr, iid = frozen_tracker()
    (c,) = tr.ingest(
        payload(raw_alert(fp="z", starts=T0 + timedelta(minutes=11))),
        now=T0 + timedelta(minutes=11),
    )
    assert c.action == "created" and c.incident_id != iid


def test_resend_after_update_window_is_duplicate():
    """Alertmanager re-sends the whole group (group_interval, repeat_interval=30m)."""
    tr, iid = frozen_tracker()
    for minutes in (1, 5, 30, 61):
        (c,) = tr.ingest(payload(raw_alert(fp="a")), now=T0 + timedelta(minutes=minutes))
        assert (c.incident_id, c.action) == (iid, "duplicate")
    assert len(tr.registry.recent()) == 1


def test_resolved_updates_status_without_rebuild():
    tr, iid = frozen_tracker()
    (c,) = tr.ingest(payload(raw_alert(fp="a", status="resolved")), now=T0 + timedelta(minutes=6))
    assert (c.incident_id, c.action) == (iid, "resolved")
    assert status_of(tr, iid, "a") == "resolved"
    assert tr.due(T0 + timedelta(minutes=7)) == []  # no rebuild
    (again,) = tr.ingest(
        payload(raw_alert(fp="a", status="resolved")), now=T0 + timedelta(minutes=8)
    )
    assert again.action == "duplicate"


def test_resolved_for_unknown_alert_is_ignored():
    tr = g.IncidentTracker()
    (c,) = tr.ingest(payload(raw_alert(fp="never", status="resolved")), now=T0)
    assert c.action == "ignored" and tr.registry.recent() == []


def test_resolved_while_settling_merges_status():
    tr = g.IncidentTracker()
    tr.ingest(payload(raw_alert(fp="a")), now=T0)
    (c,) = tr.ingest(payload(raw_alert(fp="a", status="resolved")), now=T0 + timedelta(seconds=5))
    assert c.action == "merged"


class EverythingIsOneIncident:
    def __init__(self):
        self.seen = []

    def assign(self, alert, registry, now):
        self.seen.append(alert)
        recent = registry.recent()
        return recent[0].incident_id if recent else "inc-00000000abcd"


def test_custom_strategy_hook():
    strategy = EverythingIsOneIncident()
    g.set_strategy(strategy)
    tr = g.IncidentTracker()
    a = tr.ingest(payload(raw_alert(fp="a"), key="k1"), now=T0)[0]
    b = tr.ingest(payload(raw_alert(fp="b"), key="k2"), now=T0)[0]
    assert a.incident_id == b.incident_id == "inc-00000000abcd"
    assert strategy.seen[0]["group_key"] == "k1"
    assert g.assign({"fingerprint": "q", "starts_at": "x", "group_key": "k"}) == (
        "inc-00000000abcd"
    )


def test_registry_prunes_old_incidents():
    tr = g.IncidentTracker()
    tr.ingest(payload(raw_alert()), now=T0)
    tr.ingest(payload(raw_alert(fp="b"), key="other"), now=T0 + timedelta(hours=7))
    assert len(tr.registry.recent()) == 1


def test_stale_firing_after_resolve_is_duplicate_and_stays_resolved():
    tr, iid = frozen_tracker()
    tr.ingest(payload(raw_alert(fp="a", status="resolved")), now=T0 + timedelta(minutes=2))
    (c,) = tr.ingest(payload(raw_alert(fp="a")), now=T0 + timedelta(minutes=3))
    assert c.action == "duplicate"
    assert status_of(tr, iid, "a") == "resolved"


def test_update_between_freeze_and_snapshot_keeps_original_alert():
    """A new instance (new startsAt) of a held fingerprint arriving after due() but before the
    worker snapshots must not drop the frozen alert from incident.json."""
    tr = g.IncidentTracker(settle_s=30)
    tr.ingest(payload(raw_alert(fp="a")), now=T0)
    (state,) = tr.due(T0 + timedelta(seconds=30))
    later = raw_alert(fp="a", starts=T0 + timedelta(minutes=3))
    (c,) = tr.ingest(payload(later), now=T0 + timedelta(minutes=3))
    assert c.action == "update"
    snap = tr.snapshot_alerts(state)
    assert [a["starts_at"] for a in snap] == ["2026-11-30T12:00:00.000Z"]
    assert len(state.view()["alerts"]) == 2  # original + update both visible


def test_long_running_alert_resend_after_retention_is_still_duplicate():
    tr, iid = frozen_tracker()
    for hours in (2, 4, 6, 8):  # repeat_interval re-sends keep the incident alive
        (c,) = tr.ingest(payload(raw_alert(fp="a")), now=T0 + timedelta(hours=hours))
        assert (c.incident_id, c.action) == (iid, "duplicate")
