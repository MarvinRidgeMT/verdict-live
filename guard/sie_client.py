"""Minimal client for SIE's extract endpoint, used to score guard labels with opir models.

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

Every problem raises GuardUnavailable so the caller fails closed: transport errors, any status
but 200 (redirects are not followed), a response for another model, or a label set that isn't
exactly the one requested (missing, duplicate or extra labels). `timeout_s` is a deadline for the
caller: past it the guard answers guard_unavailable. A request already on the wire can't be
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
from types import MappingProxyType
from typing import Any
from urllib.parse import quote, urlparse

import requests

DEFAULT_BASE_URL = "http://127.0.0.1:8081"
DEFAULT_TIMEOUT_S = 5.0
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


@dataclass(frozen=True)
class SieClassifier:
    base_url: str
    model: str
    timeout_s: float = DEFAULT_TIMEOUT_S
    api_key: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        url = urlparse(self.base_url)
        if url.scheme not in ("http", "https"):
            raise ValueError(f"SIE base URL must be http(s), got {self.base_url!r}")
        if url.scheme != "https" and url.hostname not in _LOOPBACK:
            raise ValueError("SIE is only reached over https (or plain http to localhost)")

    @classmethod
    def from_env(cls, model: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> SieClassifier:
        key = os.environ.get("SIE_API_KEY", "").strip() or None
        base = os.environ.get("SIE_BASE_URL", "").strip() or DEFAULT_BASE_URL
        return cls(base, model, timeout_s, key)

    def _post(self, body: dict[str, Any]) -> Any:
        url = f"{self.base_url.rstrip('/')}/v1/extract/{quote(self.model, safe='/')}"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return requests.post(
            url, json=body, headers=headers, timeout=self.timeout_s, allow_redirects=False
        )

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        body = {
            "items": [{"text": text}],
            "params": {
                "labels": list(labels),
                "instruction": instruction,
                "options": {"classification_type": "multi-label", "threshold": 0.0},
            },
        }
        started = time.monotonic()
        if not _SLOTS.acquire(blocking=False):
            raise GuardUnavailable(f"SIE guard busy: {MAX_IN_FLIGHT} calls already in flight")
        try:
            future = _POOL.submit(self._post, body)
        except RuntimeError as exc:  # pool shut down
            _SLOTS.release()
            raise GuardUnavailable("SIE guard pool unavailable") from exc
        future.add_done_callback(lambda _f: _SLOTS.release())
        try:
            resp = future.result(timeout=self.timeout_s)
        except FutureTimeout as exc:
            future.cancel()  # drops it if it never started; a running request finishes alone
            raise GuardUnavailable(f"SIE missed the {self.timeout_s}s deadline") from exc
        except requests.RequestException as exc:
            raise GuardUnavailable(f"SIE request failed: {type(exc).__name__}") from exc
        latency_ms = (time.monotonic() - started) * 1000
        if resp.status_code != 200:
            raise GuardUnavailable(f"SIE returned HTTP {resp.status_code}", resp.status_code)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise GuardUnavailable("SIE response is not JSON") from exc
        scores, tokens_in = _parse(payload, list(labels), self.model)
        return Classification(MappingProxyType(scores), latency_ms, tokens_in)
