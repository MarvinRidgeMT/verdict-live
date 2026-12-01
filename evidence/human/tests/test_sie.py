"""SieGateway: content-hash cache, one run-log line per call, cost from metered usage."""

import json
from pathlib import Path

import pytest

from evidence.human.sie import (
    FLORENCE_VQA,
    GLINER,
    WHISPER,
    SieCallError,
    SieGateway,
    SieUnavailable,
    sie_enabled,
)
from verdict_common.runlog import validate_runlog_line

INC = "inc-0123456789ab"
RUN = "run-0123456789ab"


def _whisper(_m, _i, _kw):
    return {
        "data": {"text": "payment is down", "segments": [], "duration_ms": 30000},
        "request": {"id": "req-1", "usage": {"audio_ms": 30000}},
    }


def _gliner(_m, item, _kw):
    return {
        "entities": [{"text": "payment", "label": "service name", "score": 0.9}],
        "request": {"id": "req-2", "usage": {"input_tokens": 1000}},
    }


def _gw(tmp_path: Path, serverless=None, local=None) -> SieGateway:
    return SieGateway(
        serverless=serverless,
        local=local,
        cache_dir=tmp_path / "cache",
        runlog=tmp_path / "runlog.jsonl",
        run_id=RUN,
        incident_id=INC,
    )


def _lines(tmp_path: Path) -> list[dict]:
    return [json.loads(x) for x in (tmp_path / "runlog.jsonl").read_text().splitlines()]


def test_second_call_hits_cache_zero_backend_calls(tmp_path, fake_sie) -> None:
    sie = fake_sie(_whisper)
    gw = _gw(tmp_path, serverless=sie)
    item = {"audio": {"data": b"abc", "format": "m4a"}}
    first, ev1 = gw.call("sie.transcribe", WHISPER, b"abc", item, options={"x": 1})
    again = _gw(tmp_path, serverless=sie)  # a new run, same cache dir
    second, ev2 = again.call("sie.transcribe", WHISPER, b"abc", item, options={"x": 1})
    assert first == second
    assert len(sie.calls) == 1
    assert ev1 != ev2
    hit = _lines(tmp_path)[-1]
    assert hit["cost_usd"] == 0 and hit["extra"]["cache"] == "hit"
    assert hit["extra"]["original_request_id"] == "req-1"


def test_different_options_miss_cache(tmp_path, fake_sie) -> None:
    sie = fake_sie(_whisper)
    gw = _gw(tmp_path, serverless=sie)
    item = {"audio": {"data": b"abc", "format": "m4a"}}
    gw.call("sie.transcribe", WHISPER, b"abc", item, options={"x": 1})
    gw.call("sie.transcribe", WHISPER, b"abc", item, options={"x": 2})
    assert len(sie.calls) == 2


def test_runlog_line_has_component_cost_latency(tmp_path, fake_sie) -> None:
    gw = _gw(tmp_path, serverless=fake_sie(_whisper))
    gw.call("sie.transcribe", WHISPER, b"abc", {"audio": {"data": b"abc", "format": "m4a"}})
    [line] = _lines(tmp_path)
    validate_runlog_line(line)
    assert line["component"] == "sie.transcribe"
    assert line["model"] == WHISPER
    assert line["tier"] == "0"
    assert line["latency_ms"] >= 0
    assert line["extra"]["cache"] == "miss"
    assert line["extra"]["request_id"] == "req-1"
    assert line["extra"]["backend"] == "serverless"


def test_cost_from_audio_ms(tmp_path, fake_sie) -> None:
    gw = _gw(tmp_path, serverless=fake_sie(_whisper))
    gw.call("sie.transcribe", WHISPER, b"abc", {"audio": {"data": b"abc", "format": "m4a"}})
    # $0.00276 per audio minute, 30 s
    assert _lines(tmp_path)[0]["cost_usd"] == pytest.approx(0.00138)


def test_cost_from_input_tokens(tmp_path, fake_sie) -> None:
    gw = _gw(tmp_path, serverless=fake_sie(_gliner))
    gw.call("sie.extract", GLINER, b"txt", {"text": "payment is down"}, labels=["service name"])
    line = _lines(tmp_path)[0]
    assert line["cost_usd"] == pytest.approx(1000 * 0.0929 / 1e6)
    assert line["tokens_in"] == 1000


def test_local_only_model_routes_local(tmp_path, fake_sie) -> None:
    remote, local = fake_sie(_gliner), fake_sie(lambda m, i, k: {"entities": []})
    gw = _gw(tmp_path, serverless=remote, local=local)
    gw.call("sie.image", FLORENCE_VQA, b"png", {"images": [{"data": b"png", "format": "png"}]})
    assert len(local.calls) == 1 and not remote.calls
    line = _lines(tmp_path)[0]
    assert line["extra"]["backend"] == "local" and line["cost_usd"] == 0


def test_backend_error_logs_ok_false_and_raises(tmp_path, fake_sie, failing_respond) -> None:
    gw = _gw(tmp_path, serverless=fake_sie(failing_respond))
    with pytest.raises(SieCallError, match="boom"):
        gw.call("sie.extract", GLINER, b"t", {"text": "t"})
    [line] = _lines(tmp_path)
    assert line["ok"] is False and "RuntimeError" in line["result_summary"]
    assert not list((tmp_path / "cache").rglob("*.json"))  # failures are never cached


def test_missing_backend_raises_clear_error(tmp_path) -> None:
    gw = _gw(tmp_path)
    with pytest.raises(SieUnavailable, match="SIE_API_KEY"):
        gw.call("sie.extract", GLINER, b"t", {"text": "t"})
    with pytest.raises(SieUnavailable, match="SIE_LOCAL_URL"):
        gw.call("sie.image", FLORENCE_VQA, b"p", {"images": []})


def test_counters_track_calls_and_hits(tmp_path, fake_sie) -> None:
    sie = fake_sie(_whisper)
    gw = _gw(tmp_path, serverless=sie)
    item = {"audio": {"data": b"abc", "format": "m4a"}}
    gw.call("sie.transcribe", WHISPER, b"abc", item)
    gw.call("sie.transcribe", WHISPER, b"abc", item)
    stats = gw.stats()["sie.transcribe"]
    assert stats["calls"] == 1 and stats["cache_hits"] == 1
    assert stats["cost_usd"] == pytest.approx(0.00138)


@pytest.mark.parametrize(
    ("value", "enabled"),
    [(None, True), ("on", True), ("off", False), ("0", False), ("false", False), ("OFF", False)],
)
def test_sie_enabled(monkeypatch, value, enabled) -> None:
    if value is None:
        monkeypatch.delenv("VERDICT_SIE", raising=False)
    else:
        monkeypatch.setenv("VERDICT_SIE", value)
    assert sie_enabled() is enabled
