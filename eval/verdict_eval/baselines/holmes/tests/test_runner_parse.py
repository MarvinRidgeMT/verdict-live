from types import SimpleNamespace as NS

from verdict_eval.baselines.holmes.runner import (
    TokenCapReached,
    check_budget,
    parse_final_block,
    usage_from_response,
)

LABELS = ["memory_limit_too_low", "benign_noise", "unknown"]


def _answer(label="memory_limit_too_low", **kw):
    base = {
        "cause": "adservice memory limit 64Mi is below its working set",
        "cause_label": label,
        "fix_applied": True,
        "claims_resolved": True,
        "confidence": 0.8,
        "explanation": "OOMKilled 5 times; raised limit; pods Ready",
        "escalate": False,
    }
    return {**base, **kw}


def _block(doc):
    import json

    return "```json\n" + json.dumps(doc) + "\n```"


def test_usage_splits_anthropic_prompt_tokens_into_uncached_read_and_write():
    # LiteLLM reports prompt_tokens including cached tokens for Anthropic.
    u = NS(
        prompt_tokens=1300,
        completion_tokens=40,
        cache_read_input_tokens=1000,
        cache_creation_input_tokens=200,
    )
    assert usage_from_response(u) == {
        "input_tokens": 100,
        "output_tokens": 40,
        "cache_read": 1000,
        "cache_write": 200,
    }


def test_usage_accepts_dicts_and_missing_cache_fields():
    assert usage_from_response({"prompt_tokens": 50, "completion_tokens": 5}) == {
        "input_tokens": 50,
        "output_tokens": 5,
        "cache_read": 0,
        "cache_write": 0,
    }


def test_usage_never_negative_when_prompt_excludes_cache():
    u = {"prompt_tokens": 10, "completion_tokens": 1, "cache_read_input_tokens": 900}
    assert usage_from_response(u)["input_tokens"] == 0


def test_usage_of_none_is_zero():
    assert usage_from_response(None) == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read": 0,
        "cache_write": 0,
    }


def test_check_budget_counts_all_four_token_kinds():
    calls = [{"input_tokens": 100, "output_tokens": 100, "cache_read": 300, "cache_write": 99}]
    check_budget(calls, token_cap=600, deadline=None, now=0.0)  # 599 < 600: allowed
    calls.append({"input_tokens": 1, "output_tokens": 0, "cache_read": 0, "cache_write": 0})
    try:
        check_budget(calls, token_cap=600, deadline=None, now=0.0)
    except TokenCapReached as exc:
        assert exc.reason == "token_cap"
    else:
        raise AssertionError("token cap not enforced")


def test_check_budget_stops_after_deadline():
    try:
        check_budget([], token_cap=10**9, deadline=100.0, now=100.0)
    except TokenCapReached as exc:
        assert exc.reason == "wall_cap"
    else:
        raise AssertionError("deadline not enforced")


def test_parse_takes_last_valid_block_and_ignores_prose_after_it():
    text = (
        "First guess:\n"
        + _block(_answer("unknown", confidence=0.1))
        + "\nOn reflection:\n"
        + _block(_answer())
        + "\nThat's all."
    )
    ans, errs = parse_final_block(text, LABELS)
    assert errs == []
    assert ans["cause_label"] == "memory_limit_too_low"


def test_parse_skips_a_later_invalid_block_for_an_earlier_valid_one():
    text = _block(_answer()) + "\n" + _block({"cause_label": "nope"})
    ans, errs = parse_final_block(text, LABELS)
    assert ans is not None and ans["cause_label"] == "memory_limit_too_low"


def test_parse_rejects_label_not_in_list_without_guessing():
    ans, errs = parse_final_block(_block(_answer("memory_limit_low")), LABELS)
    assert ans is None
    assert any("cause_label" in e for e in errs)


def test_parse_reports_missing_block_and_bad_json():
    assert parse_final_block("no json here", LABELS) == (None, ["no fenced json block found"])
    ans, errs = parse_final_block("```json\n{not json}\n```", LABELS)
    assert ans is None and any("not valid JSON" in e for e in errs)


def test_parse_validates_types_like_the_baseline():
    ans, errs = parse_final_block(_block(_answer(confidence=2, fix_applied="yes")), LABELS)
    assert ans is None
    assert any("confidence" in e for e in errs) and any("fix_applied" in e for e in errs)


def test_parse_defaults_escalate_to_false():
    doc = _answer()
    del doc["escalate"]
    ans, _ = parse_final_block(_block(doc), LABELS)
    assert ans["escalate"] is False


def test_validation_matches_the_plain_baselines_final_answer_checks():
    from verdict_eval.baseline.agent import validate_final_answer
    from verdict_eval.baselines.holmes.runner import validate_answer

    cases = [
        _answer(),
        _answer("nope"),
        _answer(confidence=-0.1),
        _answer(confidence=True),
        _answer(claims_resolved=None),
        _answer(escalate="no"),
        _answer(cause="  "),
        _answer(explanation=3),
    ]
    for case in cases:
        assert validate_answer(case, LABELS) == validate_final_answer(case, LABELS), case


class _Status:
    def __init__(self, value):
        self.value = value


def test_tool_event_reads_the_enum_value_and_counts_no_data_as_ok():
    from verdict_eval.baselines.holmes.runner import tool_event

    data = {
        "tool_name": "bash",
        "description": "kubectl get pods",
        "result": {"status": _Status("no_data"), "error": None, "params": {"command": "x"}},
    }
    ev = tool_event(data)
    assert ev["status"] == "no_data" and ev["ok"] is True
    assert ev["args"] == {"command": "x"} and ev["invocation"] == "kubectl get pods"
    err = tool_event({"tool_name": "bash", "result": {"status": _Status("error"), "error": "e"}})
    assert err["ok"] is False and err["error"] == "e"


def test_guard_logs_usage_synchronously_and_stops_before_a_call_over_the_cap(tmp_path):
    from verdict_eval.baselines.holmes.runner import EventLog, Guard

    log = EventLog(tmp_path / "events.jsonl")
    calls = []

    def inner(*a, **k):
        calls.append(1)
        return NS(
            model="claude-opus-5-5",
            choices=[NS(finish_reason="tool_calls")],
            usage=NS(
                prompt_tokens=700,
                completion_tokens=10,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
        )

    guard = Guard(inner, log, token_cap=1000, deadline=10**12)
    guard()
    assert guard.attempts == 1 and log.calls[0]["input_tokens"] == 700
    guard()  # 710 < 1000: allowed
    try:
        guard()  # 1420 >= 1000: refused before calling the model
    except TokenCapReached:
        pass
    assert len(calls) == 2 and guard.attempts == 2
    lines = (tmp_path / "events.jsonl").read_text().splitlines()
    assert len(lines) == 2


class RateLimitError(Exception):
    pass


class InternalServerError(Exception):
    def __init__(self, msg, status_code=500):
        super().__init__(msg)
        self.status_code = status_code


def test_limit_errors_are_recognised_like_the_baselines():
    from verdict_eval.baselines.holmes.runner import is_limit_error

    assert is_limit_error(RateLimitError("429"))
    assert is_limit_error(InternalServerError("AnthropicException - Overloaded", 500))
    assert is_limit_error(InternalServerError("x", status_code=529))
    assert not is_limit_error(InternalServerError("AnthropicException - bad request", 500))
    assert not is_limit_error(ValueError("x"))


def test_limit_errors_are_found_when_holmes_wraps_them():
    from verdict_eval.baselines.holmes.runner import is_limit_error

    try:
        try:
            raise RateLimitError("429")
        except RateLimitError as inner:
            raise RuntimeError("LLM call failed") from inner
    except RuntimeError as outer:
        assert is_limit_error(outer)
