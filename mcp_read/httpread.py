"""GET with a byte budget, so a huge backend answer can't exhaust memory before the 8k cap.

Every backend client (Kubernetes, Prometheus, Jaeger) reads through ``bounded_get``: it streams
the body, refuses a declared Content-Length over the budget, and stops reading as soon as the
budget is spent.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
CHUNK = 64 * 1024
TOTAL_TIME_FLOOR_S = 30.0


class ResponseTooLarge(RuntimeError):
    """The backend answer is bigger than the read budget; narrow the query."""


def max_response_bytes() -> int:
    try:
        return max(1024, int(os.environ.get("VERDICT_READ_MAX_RESPONSE_BYTES", "")))
    except ValueError:
        return DEFAULT_MAX_RESPONSE_BYTES


@dataclass(frozen=True)
class Body:
    status_code: int
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)


def bounded_get(
    http: Any,
    url: str,
    params: dict[str, Any] | None,
    timeout: float,
    max_bytes: int | None = None,
) -> Body:
    limit = max_bytes or max_response_bytes()
    resp = http.get(url, params=params, timeout=timeout, stream=True)
    try:
        declared = str((getattr(resp, "headers", None) or {}).get("Content-Length", ""))
        if declared.isdigit() and int(declared) > limit:
            raise ResponseTooLarge(
                f"backend answer is {int(declared)} bytes (limit {limit}); narrow the query"
            )
        data = bytearray()
        # `timeout` is per socket read; a slow trickle also gets a total budget.
        give_up = time.monotonic() + max(3 * timeout, TOTAL_TIME_FLOOR_S)
        for chunk in resp.iter_content(CHUNK):
            if time.monotonic() > give_up:
                raise ResponseTooLarge("backend answer took too long to read; narrow the query")
            data.extend(chunk)
            if len(data) > limit:
                raise ResponseTooLarge(f"backend answer exceeds {limit} bytes; narrow the query")
        return Body(resp.status_code, bytes(data))
    finally:
        close = getattr(resp, "close", None)
        if close is not None:
            close()
