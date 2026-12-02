import json

import pytest

from evidence import sie
from verdict_common.ids import new_id


def test_off_raises_disabled():
    with pytest.raises(sie.SieDisabled):
        sie.encode("embed", ["x"])


def test_job_switch_off(fake_sie, monkeypatch):
    monkeypatch.setenv("VERDICT_SIE_OFF", "rerank,decide")
    with pytest.raises(sie.SieDisabled):
        sie.score("rerank", "q", ["a"])
    assert sie.encode("embed", ["a"])  # other jobs still on


def test_cache_hit_skips_client_and_ledger(fake_sie):
    a = sie.encode("embed", ["OOMKilled exit 137"])
    b = sie.encode("embed", ["OOMKilled exit 137"])
    assert a == b
    assert fake_sie.calls == ["encode"]
    lines = sie.ledger_path().read_text().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["job"] == "embed" and rec["estimated"] is False and rec["cost_usd_est"] > 0


def test_budget_guard(fake_sie, monkeypatch):
    monkeypatch.setenv("SIE_MAX_USD", "0.000000001")
    sie.encode("embed", ["first call is allowed"])
    with pytest.raises(sie.SieBudgetExceeded):
        sie.encode("embed", ["second call is not"])
    assert sie.encode("embed", ["first call is allowed"])  # cached, still free


def test_client_error_becomes_unavailable(fake_sie):
    fake_sie.fail.add("score")
    with pytest.raises(sie.SieUnavailable):
        sie.score("rerank", "q", ["a", "b"])


def test_score_maps_back_to_indices(fake_sie):
    out = sie.score("rerank", "memory limit", ["user logged in", "memory limit too low"])
    assert out[0]["index"] == 1 and out[0]["score"] >= out[1]["score"]


def test_decide_returns_answers(fake_sie):
    ans = sie.decide("decide", "facts", {"q": {"type": "noul", "instructions": "?"}})
    assert ans == {"q": {"noul": 0.1}}


def test_runlog_line_per_uncached_call(fake_sie, tmp_path):
    from verdict_common.runlog import validate_runlog_line

    log = tmp_path / "runlog.jsonl"
    sie.set_run_context(str(log), new_id("run"), new_id("inc"))
    sie.encode("embed", ["a"])
    sie.encode("embed", ["a"])
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["component"] == "sie.embed"
    validate_runlog_line({k: v for k, v in lines[0].items() if k not in ("prev_hash", "hash")})


def test_available_needs_key_or_factory(monkeypatch):
    monkeypatch.setenv("VERDICT_SIE", "on")
    assert sie.available() is False
    monkeypatch.setenv("SIE_API_KEY", "x")
    assert sie.available() is True
