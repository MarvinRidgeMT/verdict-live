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


# --- A0 (abhinav/sie-core): options, chat, key hygiene, live encode --------------------------


def test_extract_passes_options_and_keys_cache_on_them(fake_sie):
    opts = {"relation_labels": ["connects to"], "threshold": 0.3}
    sie.extract("relex", ["cart -> redis refused"], labels=["service"], options=opts)
    assert fake_sie.kwargs[-1] == {"labels": ["service"], "options": opts}
    sie.extract("relex", ["cart -> redis refused"], labels=["service"], options=opts)
    assert fake_sie.calls == ["extract"]  # same options: cached
    sie.extract("relex", ["cart -> redis refused"], labels=["service"], options={"threshold": 0.9})
    assert fake_sie.calls == ["extract", "extract"]  # other options: a new call


def test_extract_without_options_sends_none(fake_sie):
    sie.extract("extract", ["boom"], labels=["error"])
    assert fake_sie.kwargs[-1]["options"] is None


def test_chat_returns_message_text_and_counts_prompt_tokens(fake_sie):
    out = sie.chat("guard_second", "kubectl delete namespace boutique", max_completion_tokens=16)
    assert out == "Safety: Safe\nCategories: None"
    assert fake_sie.kwargs[-1]["messages"] == [
        {"role": "user", "content": "kubectl delete namespace boutique"}
    ]
    rec = json.loads(sie.ledger_path().read_text().splitlines()[-1])
    assert rec["job"] == "guard_second" and rec["units"] == 21 and rec["estimated"] is False


def test_chat_error_becomes_unavailable(fake_sie):
    fake_sie.fail.add("chat")
    with pytest.raises(sie.SieUnavailable):
        sie.chat("guard_second", "x")


def test_api_key_never_written_or_printed(fake_sie, monkeypatch, tmp_path, capsys):
    # A fake key, built at runtime so the secret scanner doesn't flag the test itself.
    secret = "-".join(["sk", "sie", "never", "leak", "marker"])
    monkeypatch.setenv("SIE_API_KEY", secret)
    log = tmp_path / "runlog.jsonl"
    sie.set_run_context(str(log), new_id("run"), new_id("inc"))
    sie.encode("embed", ["OOMKilled"])
    sie.chat("guard_second", "patch memory limit")
    fake_sie.fail.add("score")
    with pytest.raises(sie.SieUnavailable) as err:
        sie.score("rerank", "q", ["a"])
    written = [log, sie.ledger_path(), *sie.ledger_path().parent.rglob("*.json")]
    for path in written:
        assert secret not in path.read_text(), path
    out = capsys.readouterr()
    assert secret not in out.out + out.err + str(err.value)


@pytest.mark.live
def test_live_encode_returns_1024_dims(monkeypatch):
    """Real SIE call (~$0.000001). Needs SIE_API_KEY in .env; runs with RUN_LIVE=1."""
    from evidence.config import REPO_ROOT

    env_file = REPO_ROOT / ".env"
    lines = env_file.read_text().splitlines() if env_file.is_file() else []
    key = next((ln.split("=", 1)[1].strip() for ln in lines if ln.startswith("SIE_API_KEY=")), "")
    if not key:
        pytest.skip("SIE_API_KEY not set in .env")
    monkeypatch.setenv("SIE_API_KEY", key)
    monkeypatch.setenv("VERDICT_SIE", "on")
    (out,) = sie.encode(
        "embed", ["pod cartservice OOMKilled, exit code 137"], output_types=["dense"]
    )
    assert len(out["dense"]) == 1024


def test_cost_uses_billed_credits_when_reported(fake_sie, monkeypatch):
    """SIE Serverless reports request.usage.credits_charged; 1 credit = $0.00001 (docs FAQ)."""

    def billed(model, items, output_types=None, is_query=None):
        fake_sie.calls.append("encode")
        return [
            {
                "dense": [0.0] * 4,
                "request": {"usage": {"input_tokens": 65, "credits_charged": 2}},
            }
        ]

    monkeypatch.setattr(fake_sie, "encode", billed)
    sie.encode("embed", ["OOMKilled"])
    rec = json.loads(sie.ledger_path().read_text().splitlines()[-1])
    assert rec["credits"] == 2 and rec["units"] == 65
    assert rec["cost_usd_est"] == pytest.approx(2 * 0.00001)
    assert rec["cost_source"] == "credits"


def test_cost_falls_back_to_token_price_without_credits(fake_sie):
    sie.encode("embed", ["OOMKilled exit 137"])
    rec = json.loads(sie.ledger_path().read_text().splitlines()[-1])
    assert rec["credits"] is None and rec["cost_source"] == "tokens"


# --- review fixes ----------------------------------------------------------------------------


def _batch(n: int, credits: int = 2, tokens: int = 30, req_id: str = "req-1"):
    """SIE repeats the request-scoped usage on every item of a batch (sie_sdk/types.py)."""
    usage = {"input_tokens": tokens, "credits_charged": credits}
    return [{"dense": [0.0], "request": {"id": req_id, "usage": usage}} for _ in range(n)]


def test_batch_credits_and_tokens_count_once_per_request(fake_sie, monkeypatch):
    monkeypatch.setattr(fake_sie, "encode", lambda *a, **k: _batch(3))
    sie.encode("embed", ["a", "b", "c"])
    rec = json.loads(sie.ledger_path().read_text().splitlines()[-1])
    assert rec["credits"] == 2 and rec["units"] == 30


def test_extract_cache_key_unchanged_without_options():
    payload = {"texts": ["x"], "labels": ["l"], "instruction": None, "schema": None}
    assert sie._extract_payload(["x"], ["l"], None, None, None) == payload


def test_failing_observer_never_breaks_a_call(fake_sie):
    def boom(job, result, cached):
        raise RuntimeError("observer bug")

    with sie.observe(boom):
        assert sie.encode("embed", ["ok"])


def test_key_in_an_sdk_error_is_redacted(fake_sie, monkeypatch, tmp_path):
    secret = "-".join(["sk", "sie", "redact", "me", "please"])
    monkeypatch.setenv("SIE_API_KEY", secret)
    log = tmp_path / "runlog.jsonl"
    sie.set_run_context(str(log), new_id("run"), new_id("inc"))

    def leaky(*a, **k):
        raise ConnectionError(f"401 for key {secret}")

    monkeypatch.setattr(fake_sie, "score", leaky)
    with pytest.raises(sie.SieUnavailable) as err:
        sie.score("rerank", "q", ["a"])
    assert secret not in str(err.value) and secret not in log.read_text()


def test_chat_runlog_records_completion_tokens(fake_sie, tmp_path):
    log = tmp_path / "runlog.jsonl"
    sie.set_run_context(str(log), new_id("run"), new_id("inc"))
    sie.chat("guard_second", "x")
    line = json.loads(log.read_text().splitlines()[-1])
    assert line["tokens_in"] == 21 and line["tokens_out"] == 7


def test_fresh_skips_cache_reads_but_still_writes(fake_sie):
    sie.encode("embed", ["same"])
    with sie.fresh():
        sie.encode("embed", ["same"])
    sie.encode("embed", ["same"])
    assert fake_sie.calls == ["encode", "encode"]
