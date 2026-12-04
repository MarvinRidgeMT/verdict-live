"""Minimal client for SIE's extract endpoint, used to score the guard's labels (GLiClass models).

Plain JSON over HTTP with `requests` (already a project dependency): `sie-sdk` needs Python 3.12
and pulls numpy/pillow/aiohttp, while pyproject allows 3.11.

Endpoint and shapes, checked against SIE v0.11.1:
- POST {base}/v1/extract/{model}; JSON body accepted, JSON response when `Accept: application/json`
  (packages/sie_server/src/sie_server/api/extract.py).
- params.labels / params.instruction / params.options.{classification_type, threshold}
  (packages/sie_server/src/sie_server/adapters/gliclass/__init__.py). threshold 0.0 is a
  server-side post-filter that returns every label's score; we apply our own thresholds.
- Response {"model", "items": [{"id", "classifications": [{"label", "score"}]}], "usage":
  {"input_tokens"}} (packages/sie_server/src/sie_server/types/responses.py).

Base URL (`from_env`): SIE_BASE_URL if set; else SIE Serverless (https://api.superlinked.com, the
sie_sdk default, sie_sdk/client/_shared.py SIE_SERVERLESS_BASE_URL) when SIE_API_KEY is set; else
SIE Local at http://127.0.0.1:8081. VERDICT_SIE=off: no call at all, every classify raises
GuardUnavailable (the rules still decide what they can).

Serverless answers 503 (PROVISIONING / MODEL_LOADING) while a model cold-starts and 429 over a rate
limit. Those two are retried, honouring Retry-After (seconds or an HTTP date; else 5 s / 1 s, the
sie_sdk defaults), at most MAX_ATTEMPTS times and only while the retry still fits the deadline.
A cold start can also be held and answered 200 late, so the default deadline is 30 s.
The charge comes from usage.credits_charged(_decimal), else the X-SIE-Credits-Debited(-Decimal)
header (sie_sdk/client/_shared.py parse_request_metadata); one credit is $0.00001
(https://superlinked.com/docs/cloud/faq).

Every other problem raises GuardUnavailable at once so the caller fails closed: transport
errors, any other status but 200 (redirects are not followed), a response for another model, or
a label set that isn't exactly the one requested (missing, duplicate or extra labels).
`timeout_s` is a deadline for the caller, retries included: past it the guard answers
guard_unavailable. A request already on the wire can't be
killed mid-flight (requests has no cancellation); it finishes in the background, bounded by the
same socket timeout, and its answer is discarded. At most MAX_IN_FLIGHT calls run at once; more
are refused at once (GuardUnavailable) instead of queueing. Proposals and keys only travel over
HTTPS, except to loopback.
"""

from __future__ import annotations

import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import MappingProxyType
from typing import Any
from urllib.parse import quote, urlparse

import requests

DEFAULT_BASE_URL = "http://127.0.0.1:8081"  # SIE Local
SERVERLESS_BASE_URL = "https://api.superlinked.com"  # SIE Serverless, used when only a key is set
DEFAULT_TIMEOUT_S = 30.0
RETRY_STATUSES = frozenset({429, 503})
RETRY_DEFAULT_S = MappingProxyType({429: 1.0, 503: 5.0})  # without Retry-After (sie_sdk defaults)
MIN_RETRY_S = 0.05
MAX_ATTEMPTS = 8
CREDIT_USD = 0.00001
_now = time.monotonic
_sleep = time.sleep
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_IN_FLIGHT = 4
_POOL = ThreadPoolExecutor(max_workers=MAX_IN_FLIGHT, thread_name_prefix="sie-guard")
_SLOTS = threading.BoundedSemaphore(MAX_IN_FLIGHT)


class GuardUnavailable(Exception):
    """SIE could not give a complete, valid answer (down, slow, error or malformed)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Classification:
    scores: MappingProxyType[str, float]
    latency_ms: float
    tokens_in: int
    credits: float | None = None  # SIE credits charged; None when the answer didn't say
    credits_basis: str = "none"  # usage | header | none
    attempts: int = 1  # HTTP requests made, retries included

    @property
    def cost_usd(self) -> float:
        return self.credits * CREDIT_USD if self.credits is not None else 0.0


def _score(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise GuardUnavailable(f"score is not a number: {value!r}")
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise GuardUnavailable(f"score outside [0, 1]: {value!r}")
    return float(value)


def _parse(body: Any, labels: list[str], model: str) -> tuple[dict[str, float], int]:
    if not isinstance(body, dict):
        raise GuardUnavailable("extract response is not a JSON object")
    if body.get("model") != model:
        raise GuardUnavailable("extract response is for a different model")
    try:
        (item,) = body["items"]
        classifications = item["classifications"]
        pairs = [(c["label"], _score(c["score"])) for c in classifications]
    except GuardUnavailable:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise GuardUnavailable(f"malformed extract response: {type(exc).__name__}") from exc
    got = dict(pairs)
    if len(got) != len(pairs):
        raise GuardUnavailable("extract response has duplicate labels")
    missing = [label for label in labels if label not in got]
    if missing:
        raise GuardUnavailable(f"extract response missing {len(missing)} of {len(labels)} labels")
    if set(got) - set(labels):
        raise GuardUnavailable("extract response has unexpected labels")
    usage = body.get("usage")
    tokens = usage.get("input_tokens", 0) if isinstance(usage, dict) else 0
    return {label: got[label] for label in labels}, tokens if isinstance(tokens, int) else 0


def _header(headers: Any, name: str) -> str | None:
    """Case-insensitive header lookup that works on requests' headers and on a plain dict."""
    if not headers:
        return None
    lowered = name.lower()
    for key, value in dict(headers).items():
        if str(key).lower() == lowered:
            return str(value)
    return None


def _credit_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _credits(body: Any, headers: Any) -> tuple[float | None, str]:
    """(credits, basis): usage block first, then the gateway's X-SIE-Credits-Debited headers."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if isinstance(usage, dict):
        for key in ("credits_charged_decimal", "credits_charged"):
            value = _credit_value(usage.get(key)) if key in usage else None
            if value is not None:
                return value, "usage"
    for name in ("X-SIE-Credits-Debited-Decimal", "X-SIE-Credits-Debited"):
        value = _credit_value(_header(headers, name))
        if value is not None:
            return value, "header"
    return None, "none"


def _retry_after(headers: Any) -> float | None:
    """Retry-After as seconds (delta-seconds or an HTTP date); None when absent or unusable."""
    raw = _header(headers, "Retry-After")
    if raw is None:
        return None
    raw = raw.strip()
    try:
        value = float(raw)
    except ValueError:
        try:
            when = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max((when - datetime.now(UTC)).total_seconds(), 0.0)
    return value if math.isfinite(value) and value >= 0 else None


def _error_code(resp: Any) -> str:
    """SIE's error code (X-SIE-Error-Code header or detail.code), for the message only."""
    code = _header(getattr(resp, "headers", None), "X-SIE-Error-Code")
    if code:
        return code[:40]
    try:
        detail = resp.json().get("detail")
        code = detail.get("code") if isinstance(detail, dict) else None
    except Exception:  # noqa: BLE001 - the code only decorates the message
        code = None
    return str(code)[:40] if code else "no code"


@dataclass(frozen=True)
class SieClassifier:
    base_url: str
    model: str
    timeout_s: float = DEFAULT_TIMEOUT_S
    api_key: str | None = field(default=None, repr=False)
    disabled: bool = False  # VERDICT_SIE=off: classify never touches the network

    def __post_init__(self) -> None:
        url = urlparse(self.base_url)
        if url.scheme not in ("http", "https"):
            raise ValueError(f"SIE base URL must be http(s), got {self.base_url!r}")
        if url.scheme != "https" and url.hostname not in _LOOPBACK:
            raise ValueError("SIE is only reached over https (or plain http to localhost)")

    @classmethod
    def from_env(cls, model: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> SieClassifier:
        key = os.environ.get("SIE_API_KEY", "").strip() or None
        base = os.environ.get("SIE_BASE_URL", "").strip()
        if not base:
            base = SERVERLESS_BASE_URL if key else DEFAULT_BASE_URL
        disabled = os.environ.get("VERDICT_SIE", "on").strip().lower() == "off"
        return cls(base, model, timeout_s, key, disabled)

    def _post(self, body: dict[str, Any], timeout_s: float) -> Any:
        url = f"{self.base_url.rstrip('/')}/v1/extract/{quote(self.model, safe='/')}"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return requests.post(
            url, json=body, headers=headers, timeout=timeout_s, allow_redirects=False
        )

    def _attempt(self, body: dict[str, Any], remaining: float) -> Any:
        """One HTTP request bounded by `remaining` seconds; GuardUnavailable on any failure."""
        if not _SLOTS.acquire(blocking=False):
            raise GuardUnavailable(f"SIE guard busy: {MAX_IN_FLIGHT} calls already in flight")
        try:
            future = _POOL.submit(self._post, body, remaining)
        except RuntimeError as exc:  # pool shut down
            _SLOTS.release()
            raise GuardUnavailable("SIE guard pool unavailable") from exc
        future.add_done_callback(lambda _f: _SLOTS.release())
        try:
            return future.result(timeout=remaining)
        except FutureTimeout as exc:
            future.cancel()  # drops it if it never started; a running request finishes alone
            raise GuardUnavailable(f"SIE missed the {self.timeout_s}s deadline") from exc
        except requests.RequestException as exc:
            raise GuardUnavailable(f"SIE request failed: {type(exc).__name__}") from exc

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        if self.disabled:
            raise GuardUnavailable("VERDICT_SIE=off: the guard makes no SIE call")
        body = {
            "items": [{"text": text}],
            "params": {
                "labels": list(labels),
                "instruction": instruction,
                "options": {"classification_type": "multi-label", "threshold": 0.0},
            },
        }
        started = _now()
        deadline = started + self.timeout_s
        attempts = 0
        while True:
            remaining = deadline - _now()
            if remaining <= 0:
                raise GuardUnavailable(f"SIE missed the {self.timeout_s}s deadline")
            attempts += 1
            resp = self._attempt(body, remaining)
            if resp.status_code == 200:
                break
            status = resp.status_code
            message = f"SIE returned HTTP {status} ({_error_code(resp)})"
            if status not in RETRY_STATUSES:
                raise GuardUnavailable(message, status)
            hint = _retry_after(getattr(resp, "headers", None))
            wait = max(hint if hint is not None else RETRY_DEFAULT_S[status], MIN_RETRY_S)
            if attempts >= MAX_ATTEMPTS:
                raise GuardUnavailable(f"{message} after {attempts} attempts", status)
            if _now() + wait >= deadline:
                raise GuardUnavailable(
                    f"{message}; retrying in {wait:.1f}s would miss the {self.timeout_s}s deadline",
                    status,
                )
            _sleep(wait)
        latency_ms = (_now() - started) * 1000
        try:
            payload = resp.json()
        except ValueError as exc:
            raise GuardUnavailable("SIE response is not JSON") from exc
        scores, tokens_in = _parse(payload, list(labels), self.model)
        credits, basis = _credits(payload, getattr(resp, "headers", None))
        return Classification(
            MappingProxyType(scores), latency_ms, tokens_in, credits, basis, attempts
        )
