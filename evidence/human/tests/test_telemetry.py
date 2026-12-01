"""Telemetry readers: live Prometheus/kubectl, plus record and replay for offline tests."""

import json
from datetime import UTC, datetime

import pytest

from evidence.human.telemetry import LiveKube, LiveProm, Recorder, Replay

T0 = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 1, 19, 20, tzinfo=UTC)


class _StubProm:
    def __init__(self):
        self.calls = 0

    def range(self, promql, start, end, step_s):
        self.calls += 1
        return [{"metric": {"service_name": "frontend"}, "values": [[start.timestamp(), "0.5"]]}]


class _StubKube:
    def get(self, kind, namespace):
        return [{"kind": kind, "metadata": {"name": "x", "namespace": namespace}}]


def test_record_then_replay_roundtrip(tmp_path) -> None:
    path = tmp_path / "rec.json"
    prom = Recorder(_StubProm(), path)
    live = prom.range("up", T0, T1, 30)
    kube = Recorder(_StubKube(), path)
    pods = kube.get("pods", "boutique")
    replay = Replay(path)
    assert replay.range("up", T0, T1, 30) == live
    assert replay.get("pods", "boutique") == pods
    assert json.loads(path.read_text())  # human-readable JSON on disk


def test_replay_miss_names_query(tmp_path) -> None:
    path = tmp_path / "rec.json"
    path.write_text("{}")
    with pytest.raises(KeyError, match="sum by"):
        Replay(path).range("sum by (x) (up)", T0, T1, 30)


def test_live_prom_builds_query_range_params(monkeypatch) -> None:
    seen = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    def fake_get(url, params, timeout):
        seen.update(url=url, params=params, timeout=timeout)
        return _Resp()

    monkeypatch.setattr("evidence.human.telemetry.requests.get", fake_get)
    out = LiveProm("http://prom:9090").range("up", T0, T1, 30)
    assert out == []
    assert seen["url"] == "http://prom:9090/api/v1/query_range"
    assert seen["params"]["start"] == f"{T0.timestamp():.3f}"
    assert seen["params"]["end"] == f"{T1.timestamp():.3f}"
    assert seen["params"]["step"] == "30"


def test_live_prom_error_raises(monkeypatch) -> None:
    class _Resp:
        status_code = 400

        def json(self):
            return {"status": "error", "errorType": "bad_data", "error": "parse error"}

    monkeypatch.setattr("evidence.human.telemetry.requests.get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError, match="parse error"):
        LiveProm("http://prom:9090").range("up{", T0, T1, 30)


def test_live_kube_pins_context_and_is_read_only(monkeypatch) -> None:
    seen = {}

    class _Proc:
        returncode = 0
        stdout = json.dumps({"items": [{"metadata": {"name": "a"}}]})
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return _Proc()

    monkeypatch.setattr("evidence.human.telemetry.subprocess.run", fake_run)
    items = LiveKube().get("pods", "boutique")
    assert items == [{"metadata": {"name": "a"}}]
    cmd = seen["cmd"]
    assert cmd[:2] == ["kubectl", "get"]
    assert "--context" in cmd and cmd[cmd.index("--context") + 1] == "kind-verdict"
    assert "--show-managed-fields" in cmd


def test_live_kube_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="secrets"):
        LiveKube().get("secrets", "boutique")
