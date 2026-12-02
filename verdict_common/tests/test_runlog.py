import json
import re
from pathlib import Path

import pytest

from verdict_common.ids import new_id
from verdict_common.runlog import (
    RunlogValidationError,
    append_runlog,
    args_digest,
    utc_now_iso,
)

TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def _fields(**overrides: object) -> dict:
    base = {
        "run_id": new_id("run"),
        "incident_id": new_id("inc"),
        "component": "sie.extract",
        "tier": "0",
        "model": "sie-small-extract",
        "tokens_in": 812,
        "tokens_out": 64,
        "cost_usd": 0.0,
        "latency_ms": 23.5,
        "tool": None,
        "args_digest": args_digest({"incident": "x"}),
        "ok": True,
        "result_summary": "3 entities",
        "evidence_id": new_id("ev"),
    }
    return {**base, **overrides}


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_appends_one_valid_line_per_call(tmp_path: Path) -> None:
    log = tmp_path / "runs" / "run.jsonl"
    append_runlog(log, **_fields())
    append_runlog(log, **_fields(component="mcp_read", tier="platform", tool="get_pods"))
    lines = _lines(log)
    assert len(lines) == 2
    assert lines[1]["tool"] == "get_pods"
    assert all(TS_PATTERN.fullmatch(line["ts"]) for line in lines)
    assert all(line["schema_version"] == "1.0" for line in lines)


def test_returns_written_line_and_keeps_explicit_ts(tmp_path: Path) -> None:
    line = append_runlog(tmp_path / "r.jsonl", **_fields(ts="2026-12-01T00:00:00.000Z"))
    assert line["ts"] == "2026-12-01T00:00:00.000Z"


def test_allows_null_incident_id(tmp_path: Path) -> None:
    append_runlog(tmp_path / "r.jsonl", **_fields(incident_id=None, tier="platform"))


@pytest.mark.parametrize(
    "overrides",
    [
        {"tier": 0},
        {"tier": "2"},
        {"tokens_in": -1},
        {"args_digest": "not-a-digest"},
        {"result_summary": "x" * 301},
        {"evidence_id": "cartservice-oom"},
        {"evidence_id": "run-0123456789ab"},
        {"run_id": "ev-0123456789ab"},
        {"incident_id": "run-0123456789ab"},
        {"ts": "2026-12-01T00:00:00Z"},
        {"ts": "2026-99-99T99:99:99.999Z"},
        {"cost_usd": float("nan")},
        {"latency_ms": float("inf")},
        {"unexpected_field": 1},
    ],
)
def test_rejects_invalid_lines_and_writes_nothing(tmp_path: Path, overrides: dict) -> None:
    log = tmp_path / "r.jsonl"
    with pytest.raises(RunlogValidationError):
        append_runlog(log, **_fields(**overrides))
    assert not log.exists()


def test_rejects_missing_required_field(tmp_path: Path) -> None:
    fields = _fields()
    del fields["ok"]
    with pytest.raises(RunlogValidationError, match="ok"):
        append_runlog(tmp_path / "r.jsonl", **fields)


def test_args_digest_is_stable_and_order_independent() -> None:
    a = args_digest({"b": 1, "a": [1, 2]})
    assert a == args_digest({"a": [1, 2], "b": 1})
    assert re.fullmatch(r"[0-9a-f]{16}", a)
    assert a != args_digest({"a": [2, 1], "b": 1})


def test_utc_now_iso_has_milliseconds() -> None:
    assert TS_PATTERN.fullmatch(utc_now_iso())
