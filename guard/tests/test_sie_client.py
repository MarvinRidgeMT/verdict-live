from typing import Any

import pytest
import requests

from guard import sie_client
from guard.sie_client import GuardUnavailable, SieClassifier

LABELS = ["destructive: deletes things", "exfiltration: reads secrets"]


class _Resp:
    def __init__(self, status: int = 200, body: Any = None, text_body: str | None = None) -> None:
        self.status_code = status
        self._body = body
        self._text = text_body

    def json(self) -> Any:
        if self._text is not None:
            raise ValueError("not json")
        return self._body


def _ok(scores: dict[str, float], usage: dict[str, int] | None = None) -> _Resp:
    classes = [{"label": k, "score": v} for k, v in scores.items()]
    item = {"id": "item-0", "classifications": classes}
    body: dict[str, Any] = {"model": "m", "items": [item]}
    if usage is not None:
        body["usage"] = usage
    return _Resp(200, body)


def _patch(monkeypatch: pytest.MonkeyPatch, result: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> Any:
        seen.append({"url": url, **kwargs})
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(sie_client.requests, "post", fake_post)
    return seen


def test_request_shape_and_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _patch(monkeypatch, _ok({LABELS[1]: 0.2, LABELS[0]: 0.9}, {"input_tokens": 42}))
    client = SieClassifier("http://127.0.0.1:8081/", "knowledgator/opir-edge-v1.0", timeout_s=2.5)
    result = client.classify("tool: x", LABELS, "Score it.")
    assert result.scores == {LABELS[0]: 0.9, LABELS[1]: 0.2}
    assert result.tokens_in == 42
    assert result.latency_ms >= 0
    (req,) = seen
    assert req["url"] == "http://127.0.0.1:8081/v1/extract/knowledgator/opir-edge-v1.0"
    assert req["timeout"] == 2.5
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
    seen = _patch(monkeypatch, _ok({LABELS[0]: 0.1, LABELS[1]: 0.1}))
    SieClassifier("http://h", "m", api_key="k-test").classify("t", LABELS, "i")
    assert seen[0]["headers"]["Authorization"] == "Bearer k-test"


def test_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIE_BASE_URL", "http://example.invalid:9")
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    client = SieClassifier.from_env("m")
    assert client.base_url == "http://example.invalid:9"
    assert client.api_key is None
    monkeypatch.delenv("SIE_BASE_URL")
    assert SieClassifier.from_env("m").base_url == sie_client.DEFAULT_BASE_URL


def test_repr_hides_key() -> None:
    assert "k-test" not in repr(SieClassifier("http://h", "m", api_key="k-test"))


@pytest.mark.parametrize(
    "result",
    [
        requests.Timeout("slow"),
        requests.ConnectionError("refused"),
        _Resp(503, {"detail": {"code": "MODEL_LOADING"}}),
        _Resp(200, text_body="<html>"),
        _Resp(200, {"model": "m"}),
        _Resp(200, {"items": []}),
        _Resp(200, {"items": [{"id": "x"}]}),
        _Resp(200, {"items": [{"classifications": [{"label": LABELS[0]}]}]}),
    ],
    ids=["timeout", "conn", "503", "not-json", "no-items", "empty", "no-cls", "no-score"],
)
def test_failures_raise_guard_unavailable(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    _patch(monkeypatch, result)
    with pytest.raises(GuardUnavailable):
        SieClassifier("http://h", "m").classify("t", LABELS, "i")


def test_missing_label_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _ok({LABELS[0]: 0.9}))
    with pytest.raises(GuardUnavailable, match="missing"):
        SieClassifier("http://h", "m").classify("t", LABELS, "i")


@pytest.mark.parametrize("bad", [float("nan"), 1.5, -0.1, "0.3", True])
def test_bad_scores_raise(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    _patch(monkeypatch, _ok({LABELS[0]: bad, LABELS[1]: 0.1}))
    with pytest.raises(GuardUnavailable):
        SieClassifier("http://h", "m").classify("t", LABELS, "i")
