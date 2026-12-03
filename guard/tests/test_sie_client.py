# ruff: noqa: E501  (parametrize ids read better on one line)
import time
from typing import Any

import pytest
import requests

from guard import sie_client
from guard.sie_client import GuardUnavailable, SieClassifier

MODEL = "knowledgator/opir-edge-v1.0"
LABELS = ["deletes things", "reads secrets"]


class _Resp:
    def __init__(self, status: int = 200, body: Any = None, text_body: str | None = None) -> None:
        self.status_code = status
        self._body = body
        self._text = text_body

    def json(self) -> Any:
        if self._text is not None:
            raise ValueError("not json")
        return self._body


def _ok(
    pairs: list[tuple[str, Any]], usage: dict[str, int] | None = None, model: str = MODEL
) -> _Resp:
    classes = [{"label": k, "score": v} for k, v in pairs]
    body: dict[str, Any] = {"model": model, "items": [{"id": "item-0", "classifications": classes}]}
    if usage is not None:
        body["usage"] = usage
    return _Resp(200, body)


def _patch(monkeypatch: pytest.MonkeyPatch, result: Any, delay_s: float = 0.0) -> list[dict]:
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> Any:
        seen.append({"url": url, **kwargs})
        if delay_s:
            time.sleep(delay_s)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(sie_client.requests, "post", fake_post)
    return seen


def test_request_shape_and_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _patch(monkeypatch, _ok([(LABELS[1], 0.2), (LABELS[0], 0.9)], {"input_tokens": 42}))
    client = SieClassifier("http://127.0.0.1:8081/", MODEL, timeout_s=2.5)
    result = client.classify("tool: x", LABELS, "Score it.")
    assert dict(result.scores) == {LABELS[0]: 0.9, LABELS[1]: 0.2}
    assert result.tokens_in == 42
    assert result.latency_ms >= 0
    (req,) = seen
    assert req["url"] == "http://127.0.0.1:8081/v1/extract/knowledgator/opir-edge-v1.0"
    assert req["timeout"] == pytest.approx(2.5, abs=0.1)  # the time left of the deadline
    assert req["allow_redirects"] is False
    assert req["headers"]["Accept"] == "application/json"
    assert "Authorization" not in req["headers"]
    assert req["json"] == {
        "items": [{"text": "tool: x"}],
        "params": {
            "labels": LABELS,
            "instruction": "Score it.",
            "options": {"classification_type": "multi-label", "threshold": 0.0},
        },
    }


def test_bearer_header_only_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _patch(monkeypatch, _ok([(LABELS[0], 0.1), (LABELS[1], 0.1)]))
    SieClassifier("https://sie.example", MODEL, api_key="k-test").classify("t", LABELS, "i")
    assert seen[0]["headers"]["Authorization"] == "Bearer k-test"


@pytest.mark.parametrize("key", [None, "k-test"])
@pytest.mark.parametrize("base", ["http://sie.example", "http://10.0.0.5:8080", "ftp://x"])
def test_plain_http_only_to_loopback(base: str, key: str | None) -> None:
    with pytest.raises(ValueError):
        SieClassifier(base, MODEL, api_key=key)


def test_plain_http_to_loopback_with_key_is_allowed() -> None:
    SieClassifier("http://localhost:8081", MODEL, api_key="k-test")


def test_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIE_BASE_URL", "https://example.invalid:9")
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    client = SieClassifier.from_env(MODEL)
    assert client.base_url == "https://example.invalid:9"
    assert client.api_key is None
    monkeypatch.delenv("SIE_BASE_URL")
    assert SieClassifier.from_env(MODEL).base_url == sie_client.DEFAULT_BASE_URL


def test_repr_hides_key() -> None:
    assert "k-test" not in repr(SieClassifier("https://h", MODEL, api_key="k-test"))


@pytest.mark.parametrize(
    "result",
    [
        requests.Timeout("slow"),
        requests.ConnectionError("refused"),
        _Resp(503, {"detail": {"code": "MODEL_LOADING"}}),
        _Resp(302, {}),
        _Resp(200, text_body="<html>"),
        _Resp(200, [1, 2]),
        _Resp(200, {"model": MODEL}),
        _Resp(200, {"model": MODEL, "items": []}),
        _Resp(200, {"model": MODEL, "items": [{"id": "x"}]}),
        _Resp(200, {"model": MODEL, "items": [{"classifications": [{"label": LABELS[0]}]}]}),
    ],
    ids=[
        "timeout",
        "conn",
        "503",
        "redirect",
        "not-json",
        "list",
        "no-items",
        "empty",
        "no-cls",
        "no-score",
    ],
)
def test_failures_raise_guard_unavailable(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    _patch(monkeypatch, result)
    with pytest.raises(GuardUnavailable):
        SieClassifier("http://localhost", MODEL, timeout_s=1.0).classify("t", LABELS, "i")


def test_status_code_is_kept_for_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _Resp(503, {}))
    with pytest.raises(GuardUnavailable) as info:
        SieClassifier("http://localhost", MODEL, timeout_s=1.0).classify("t", LABELS, "i")
    assert info.value.status_code == 503


@pytest.mark.parametrize(
    "pairs,match",
    [
        ([(LABELS[0], 0.9)], "missing"),
        ([(LABELS[0], 0.9), (LABELS[1], 0.1), (LABELS[0], 0.0)], "duplicate"),
        ([(LABELS[0], 0.9), (LABELS[1], 0.1), ("other", 0.5)], "unexpected"),
    ],
)
def test_label_set_must_match_exactly(
    monkeypatch: pytest.MonkeyPatch, pairs: list[tuple[str, float]], match: str
) -> None:
    _patch(monkeypatch, _ok(pairs))
    with pytest.raises(GuardUnavailable, match=match):
        SieClassifier("http://localhost", MODEL).classify("t", LABELS, "i")


def test_wrong_model_in_response_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _ok([(LABELS[0], 0.1), (LABELS[1], 0.1)], model="someone/else"))
    with pytest.raises(GuardUnavailable, match="model"):
        SieClassifier("http://localhost", MODEL).classify("t", LABELS, "i")


@pytest.mark.parametrize("bad", [float("nan"), 1.5, -0.1, "0.3", True])
def test_bad_scores_raise(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    _patch(monkeypatch, _ok([(LABELS[0], bad), (LABELS[1], 0.1)]))
    with pytest.raises(GuardUnavailable):
        SieClassifier("http://localhost", MODEL).classify("t", LABELS, "i")


def test_total_deadline_not_just_socket_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that keeps the connection busy past the deadline still fails fast."""
    _patch(monkeypatch, _ok([(LABELS[0], 0.1), (LABELS[1], 0.1)]), delay_s=1.0)
    started = time.monotonic()
    with pytest.raises(GuardUnavailable, match="deadline"):
        SieClassifier("http://localhost", MODEL, timeout_s=0.2).classify("t", LABELS, "i")
    assert time.monotonic() - started < 0.8


def test_busy_guard_refuses_instead_of_queueing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Past MAX_IN_FLIGHT concurrent calls, a new one fails closed at once."""
    taken = 0
    while sie_client._SLOTS.acquire(blocking=False):
        taken += 1
    try:
        _patch(monkeypatch, _ok([(LABELS[0], 0.1), (LABELS[1], 0.1)]))
        with pytest.raises(GuardUnavailable, match="busy"):
            SieClassifier("http://localhost", MODEL).classify("t", LABELS, "i")
    finally:
        for _ in range(taken):
            sie_client._SLOTS.release()


def test_slots_are_returned_after_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _ok([(LABELS[0], 0.1), (LABELS[1], 0.1)]))
    client = SieClassifier("http://localhost", MODEL)
    for _ in range(sie_client.MAX_IN_FLIGHT * 3):
        client.classify("t", LABELS, "i")
    time.sleep(0.05)
    assert sie_client._SLOTS.acquire(blocking=False)
    sie_client._SLOTS.release()
