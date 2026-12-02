"""ClusterPlatform without a cluster: catalog, alert waiting, load and leak checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from verdict_eval.history.platform import WATCHDOG, ClusterPlatform


class Clock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _alert(name: str, starts: str, ns: str = "boutique") -> dict[str, Any]:
    return {"labels": {"alertname": name, "namespace": ns}, "startsAt": starts}


def test_train_variants_only_and_well_formed() -> None:
    vs = ClusterPlatform().load_train_variants()
    assert len(vs) >= 30
    assert {v.split for v in vs} == {"train"}
    assert all(v.time_to_alert_s and v.time_to_alert_s > 0 for v in vs)
    assert all(":" in v.label for v in vs)
    assert all(v.root_cause["causes"] for v in vs)


def test_wait_for_alert_ignores_old_watchdog_and_other_namespaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    p = ClusterPlatform(sleep=clock.sleep, clock=clock)
    since = 1_764_700_000.0  # 2025-12-02T18:26:40Z
    polls = [
        [_alert(WATCHDOG, "2025-12-02T18:30:00Z")],
        [_alert("Old", "2025-12-02T18:00:00Z"), _alert("X", "2025-12-02T18:30:00Z", ns="other")],
        [_alert("ContainerOOMKilled", "2025-12-02T18:28:00Z")],
    ]
    calls = iter(polls)

    def fake_alerts(self: ClusterPlatform) -> list[dict[str, Any]]:
        raw = next(calls)
        return [
            a
            for a in raw
            if a["labels"]["alertname"] != WATCHDOG and a["labels"]["namespace"] == "boutique"
        ]

    monkeypatch.setattr(ClusterPlatform, "_alerts", fake_alerts)
    alert = p.wait_for_alert(since, timeout_s=60)
    assert alert is not None
    assert alert.payload["labels"]["alertname"] == "ContainerOOMKilled"
    assert alert.fired_at == pytest.approx(since + 80)


def test_wait_for_alert_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    p = ClusterPlatform(sleep=clock.sleep, clock=clock)
    monkeypatch.setattr(ClusterPlatform, "_alerts", lambda self: [])
    assert p.wait_for_alert(0.0, timeout_s=30) is None
    assert clock.t >= 1_030.0


def test_wait_for_alert_survives_a_failed_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    p = ClusterPlatform(sleep=clock.sleep, clock=clock)
    state = {"n": 0}

    def flaky(self: ClusterPlatform) -> list[dict[str, Any]]:
        state["n"] += 1
        if state["n"] == 1:
            raise ConnectionError("alertmanager restarting")
        return [_alert("PodCrashLooping", "2025-12-02T18:28:00Z")]

    monkeypatch.setattr(ClusterPlatform, "_alerts", flaky)
    assert p.wait_for_alert(1_764_700_000.0, timeout_s=60) is not None


def test_set_load_only_reports_the_running_factor() -> None:
    p = ClusterPlatform()
    assert p.set_load(1.0) is True
    assert p.set_load(1.5) is False


def test_clear_without_inject_is_a_noop() -> None:
    ClusterPlatform().clear(None)  # healthy sample: nothing injected, nothing to clear


def test_leak_findings(tmp_path: Path) -> None:
    p = ClusterPlatform()
    (tmp_path / "logs").mkdir()
    (tmp_path / "incident.json").write_text(json.dumps({"alerts": [{"name": "PodCrashLooping"}]}))
    (tmp_path / "logs" / "a.log").write_text("GET /test 200 latency=3ms\n")
    assert p.leak_findings(tmp_path) == []  # upstream log words are not harness leaks
    (tmp_path / "metrics.json").write_text(json.dumps({"note": "chaos run"}))
    (tmp_path / "logs" / "b.log").write_text("ground_truth loaded\n")
    found = p.leak_findings(tmp_path)
    assert "metrics.json: chaos" in found
    assert any(f.startswith("logs/b.log:") for f in found)
