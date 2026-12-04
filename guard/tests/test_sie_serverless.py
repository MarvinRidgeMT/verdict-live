# ruff: noqa: E501  (credit fixtures read better on one line)
"""SIE Serverless behaviour of the guard client: base URL default, VERDICT_SIE=off, retries on
cold start (503) and rate limits (429) within the deadline, and credits for the run log.

Fake HTTP layer and fake clock: nothing here reaches the network or really sleeps."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import MappingProxyType
from typing import Any

import pytest
import requests

from guard import gate, sie_client
from guard.policy import LABELS
from guard.proposal import ProposedCall
from guard.sie_client import Classification, GuardUnavailable, SieClassifier
from guard.thresholds import Thresholds

MODEL = "knowledgator/gliclass-instruct-large-v1.0"
LABELS2 = ["deletes things", "reads secrets"]


class _Resp:
    def __init__(self, status: int, body: Any = None, headers: dict[str, str] | None = None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self) -> Any:
        return self._body


def ok(usage: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> _Resp:
    body: dict[str, Any] = {
        "model": MODEL,
        "items": [{"id": "0", "classifications": [{"label": x, "score": 0.1} for x in LABELS2]}],
    }
    if usage is not None:
        body["usage"] = usage
    return _Resp(200, body, headers)


def busy(status: int, code: str, retry_after: str | None = None) -> _Resp:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return _Resp(status, {"detail": {"code": code, "message": "wait"}}, headers)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(sie_client, "_now", c.now)
    monkeypatch.setattr(sie_client, "_sleep", c.sleep)
    return c


def script(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[dict[str, Any]]:
    """requests.post answers these in order (an exception is raised); the last one repeats."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> Any:
        seen.append({"url": url, **kwargs})
        answer = answers[min(len(seen), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sie_client.requests, "post", fake_post)
    return seen


def client(timeout_s: float = 30.0) -> SieClassifier:
    return SieClassifier("https://api.superlinked.com", MODEL, timeout_s, "k-test")


# ---------- base URL and VERDICT_SIE ----------


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for var in ("SIE_BASE_URL", "SIE_API_KEY", "VERDICT_SIE"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_key_without_base_url_means_serverless(env: pytest.MonkeyPatch) -> None:
    env.setenv("SIE_API_KEY", "k-test")
    c = SieClassifier.from_env(MODEL)
    assert c.base_url == sie_client.SERVERLESS_BASE_URL == "https://api.superlinked.com"
    assert c.api_key == "k-test"


def test_base_url_wins_over_the_serverless_default(env: pytest.MonkeyPatch) -> None:
    env.setenv("SIE_API_KEY", "k-test")
    env.setenv("SIE_BASE_URL", "http://127.0.0.1:8081")
    assert SieClassifier.from_env(MODEL).base_url == "http://127.0.0.1:8081"


def test_no_key_no_base_url_stays_local(env: pytest.MonkeyPatch) -> None:
    assert SieClassifier.from_env(MODEL).base_url == sie_client.DEFAULT_BASE_URL


def test_key_never_in_repr(env: pytest.MonkeyPatch) -> None:
    env.setenv("SIE_API_KEY", "k-secret-test")
    assert "k-secret-test" not in repr(SieClassifier.from_env(MODEL))


@pytest.mark.parametrize("value", ["off", "OFF", " off "])
def test_verdict_sie_off_makes_no_call(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("SIE_API_KEY", "k-test")
    env.setenv("VERDICT_SIE", value)
    seen = script(env, ok())
    with pytest.raises(GuardUnavailable, match="VERDICT_SIE=off"):
        SieClassifier.from_env(MODEL).classify("t", LABELS2, "i")
    assert seen == []


def test_default_deadline_covers_a_held_cold_start() -> None:
    # Serverless can hold a cold request and answer 200 late (24 s seen on 2026-12-02).
    assert sie_client.DEFAULT_TIMEOUT_S >= 25


# ---------- retries ----------


def test_503_model_loading_honours_retry_after(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(503, "MODEL_LOADING", "2"), ok())
    result = client().classify("t", LABELS2, "i")
    assert len(seen) == 2 and clock.slept == [2.0]
    assert result.attempts == 2


def test_503_provisioning_without_retry_after_waits_the_default(monkeypatch, clock) -> None:
    script(monkeypatch, busy(503, "PROVISIONING"), ok())
    client().classify("t", LABELS2, "i")
    assert clock.slept == [sie_client.RETRY_DEFAULT_S[503]]


def test_429_rate_limit_retries(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(429, "RATE_LIMIT"), busy(429, "RATE_LIMIT", "1"), ok())
    assert client().classify("t", LABELS2, "i").attempts == 3
    assert len(seen) == 3 and clock.slept == [sie_client.RETRY_DEFAULT_S[429], 1.0]


def test_retry_after_as_http_date(monkeypatch, clock) -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=4), usegmt=True)
    script(monkeypatch, busy(503, "MODEL_LOADING", when), ok())
    client().classify("t", LABELS2, "i")
    assert 2.0 <= clock.slept[0] <= 4.0


def test_gives_up_at_the_deadline_and_fails_closed(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(503, "PROVISIONING", "5"))
    with pytest.raises(GuardUnavailable) as err:
        client(timeout_s=12).classify("t", LABELS2, "i")
    assert err.value.status_code == 503 and "PROVISIONING" in str(err.value)
    assert sum(clock.slept) <= 12 and len(seen) == 3  # 0 s, 5 s, 10 s; a 15 s retry won't fit


def test_retry_after_past_the_deadline_fails_at_once(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(429, "RATE_LIMIT", "60"))
    with pytest.raises(GuardUnavailable) as err:
        client(timeout_s=30).classify("t", LABELS2, "i")
    assert err.value.status_code == 429 and clock.slept == [] and len(seen) == 1


def test_attempts_are_capped_even_with_retry_after_zero(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(503, "MODEL_LOADING", "0"))
    with pytest.raises(GuardUnavailable):
        client().classify("t", LABELS2, "i")
    assert len(seen) == sie_client.MAX_ATTEMPTS


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 413, 422, 500, 502, 504])
def test_other_statuses_fail_closed_without_retry(monkeypatch, clock, status) -> None:
    seen = script(monkeypatch, busy(status, "MODEL_NOT_FOUND", "1"), ok())
    with pytest.raises(GuardUnavailable) as err:
        client().classify("t", LABELS2, "i")
    assert err.value.status_code == status and len(seen) == 1 and clock.slept == []


@pytest.mark.parametrize(
    "exc",
    [requests.ConnectionError("down"), requests.Timeout("slow"), requests.exceptions.SSLError("x")],
)
def test_transport_errors_fail_closed_without_retry(monkeypatch, clock, exc) -> None:
    seen = script(monkeypatch, exc, ok())
    with pytest.raises(GuardUnavailable):
        client().classify("t", LABELS2, "i")
    assert len(seen) == 1


def test_a_malformed_answer_after_a_retry_still_fails_closed(monkeypatch, clock) -> None:
    script(monkeypatch, busy(503, "MODEL_LOADING", "1"), _Resp(200, {"model": MODEL, "items": []}))
    with pytest.raises(GuardUnavailable, match="malformed"):
        client().classify("t", LABELS2, "i")


def test_each_attempt_gets_only_the_time_left(monkeypatch, clock) -> None:
    seen = script(monkeypatch, busy(503, "MODEL_LOADING", "8"), ok())
    client(timeout_s=30).classify("t", LABELS2, "i")
    assert seen[0]["timeout"] == pytest.approx(30) and seen[1]["timeout"] == pytest.approx(22)


# ---------- credits ----------


@pytest.mark.parametrize(
    ("usage", "headers", "credits", "basis"),
    [
        ({"input_tokens": 60, "credits_charged": 2, "credits_charged_decimal": "2.000000"}, {}, 2.0, "usage"),
        ({"input_tokens": 60, "credits_charged": 3}, {}, 3.0, "usage"),
        ({"input_tokens": 60}, {"X-SIE-Credits-Debited": "2"}, 2.0, "header"),
        ({"input_tokens": 60}, {"x-sie-credits-debited-decimal": "1.500000", "x-sie-credits-debited": "2"}, 1.5, "header"),
        ({"input_tokens": 60}, {}, None, "none"),
        ({"credits_charged": -1}, {"X-SIE-Credits-Debited": "abc"}, None, "none"),
        ({"credits_charged": True}, {}, None, "none"),
    ],
)  # fmt: skip
def test_credits_from_usage_then_header(monkeypatch, clock, usage, headers, credits, basis) -> None:
    script(monkeypatch, ok(usage, headers))
    result = client().classify("t", LABELS2, "i")
    assert result.credits == credits and result.credits_basis == basis


def test_classification_defaults_keep_old_callers_working() -> None:
    c = Classification(MappingProxyType({"a": 0.1}), 1.0, 1)
    assert (c.credits, c.credits_basis, c.attempts) == (None, "none", 1)


# ---------- run-log cost ----------


class Scored:
    model = MODEL

    def __init__(self, credits: float | None, basis: str, attempts: int = 1) -> None:
        self.result = Classification(
            MappingProxyType({lab.prompt: 0.0 for lab in LABELS}), 5.0, 60, credits, basis, attempts
        )

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        return self.result


def _line(tmp_path, classifier) -> dict[str, Any]:
    thr = Thresholds.build(MODEL, {lab.name: 0.9 for lab in LABELS})
    call = ProposedCall(
        "kubectl", "Deployment/boutique/cartservice", "kubectl get pods -n boutique"
    )
    path = tmp_path / "runlog.jsonl"
    gate.check_call(
        call, classifier=classifier, thresholds=thr, runlog_path=path,
        run_id="run-0123456789ab", incident_id=None, tier="1",
    )  # fmt: skip
    (line,) = [json.loads(x) for x in path.read_text().splitlines()]
    return line


def test_runlog_cost_is_credits_times_price(tmp_path) -> None:
    line = _line(tmp_path, Scored(2.0, "usage", attempts=2))
    assert line["cost_usd"] == pytest.approx(2 * 0.00001)
    assert line["extra"]["cost_basis"] == "usage"
    assert line["extra"]["sie_attempts"] == 2


def test_runlog_cost_zero_when_not_reported(tmp_path) -> None:
    line = _line(tmp_path, Scored(None, "none"))
    assert line["cost_usd"] == 0.0 and line["extra"]["cost_basis"] == "none"


def test_runlog_cost_zero_when_guard_unavailable(tmp_path) -> None:
    class Down:
        model = MODEL

        def classify(self, *a: Any) -> Classification:
            raise GuardUnavailable("SIE returned HTTP 404", 404)

    line = _line(tmp_path, Down())
    assert line["ok"] is False and line["cost_usd"] == 0.0
    assert line["extra"]["cost_basis"] == "none"
