"""Prometheus read helpers with a guard against expensive queries.

These functions are also what the baseline's ``promql`` tool wraps (P5), so both systems get the
same observability.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import Any

from mcp_read.httpread import bounded_get
from mcp_read.kube import HttpSession
from mcp_read.sanitize import scrub_map

MAX_RANGE_MINUTES = 360  # 6h
QUERY_TIMEOUT_S = 10.0
MAX_POINTS = 720
MAX_QUERY_LEN = 2000
DOWNSAMPLE_POINTS = 24
MAX_SERIES_SHOWN = 20

MIN_SUBQUERY_STEP_S = 1.0
MAX_SUBQUERY_POINTS = 5000
_BRACKET_RE = re.compile(r"\[([^\]]*)\]")
_DURATION_PART = re.compile(r"(\d+)(ms|s|m|h|d|w|y)")
_UNIT_S = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}
_NAMELESS_SELECTOR = re.compile(r"(?<![\w:])\{([^}]*)\}")
_EXACT_MATCHER = re.compile(r"""^\w+\s*=\s*(?:"[^"]+"|'[^']+'|`[^`]+`)$""")
_STRING_LITERAL = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`""")


class PromQLRejected(ValueError):
    """The query was refused by the guard before it reached Prometheus."""


def parse_duration(text: str) -> float:
    """PromQL duration (compound allowed, e.g. 1h30m, 500ms) in seconds."""
    text = text.strip()
    parts = _DURATION_PART.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise PromQLRejected(f"cannot read the duration {text!r}; use e.g. 5m, 1h30m")
    return sum(int(n) * _UNIT_S[u] for n, u in parts)


def _check_brackets(promql: str) -> None:
    """Range selectors and subqueries: at most 6h, and subquery steps of at least 1s.
    String literals are blanked first so regex classes like "[a-z0-9]+" aren't read as ranges."""
    code = _STRING_LITERAL.sub('""', promql)
    for match in _BRACKET_RE.finditer(code):
        range_part, _, step_part = match.group(1).partition(":")
        seconds = parse_duration(range_part)
        if seconds > MAX_RANGE_MINUTES * 60:
            raise PromQLRejected("range selectors/subqueries longer than 6h are not allowed")
        if step_part.strip():
            step = parse_duration(step_part)
            if step < MIN_SUBQUERY_STEP_S or seconds / step > MAX_SUBQUERY_POINTS:
                raise PromQLRejected(
                    "subquery resolution too fine; use a step of 1s or more "
                    f"and at most {MAX_SUBQUERY_POINTS} points"
                )


def guard_promql(promql: str, minutes: float | None = None) -> None:
    """Reject obviously expensive or unbounded queries."""
    if not isinstance(promql, str) or not promql.strip():
        raise PromQLRejected("empty query")
    if len(promql) > MAX_QUERY_LEN:
        raise PromQLRejected(f"query longer than {MAX_QUERY_LEN} characters")
    if minutes is not None and (minutes <= 0 or minutes > MAX_RANGE_MINUTES):
        raise PromQLRejected(f"range must be within 1..{MAX_RANGE_MINUTES} minutes (6h)")
    if "#" in _STRING_LITERAL.sub('""', promql):
        raise PromQLRejected("PromQL comments (#) are not allowed; remove them")
    if re.search(r"__name__\s*(=~|!~)", promql):
        raise PromQLRejected("regex matchers on __name__ scan every series; name the metric")
    _check_brackets(promql)
    # A selector without a metric name must pin at least one label to an exact value;
    # otherwise matchers like !="" or =~".*" select (nearly) every series in the TSDB.
    for selector in _NAMELESS_SELECTOR.finditer(promql):
        matchers = [m.strip() for m in selector.group(1).split(",") if m.strip()]
        if not any(_EXACT_MATCHER.match(m) for m in matchers):
            raise PromQLRejected(
                "a selector without a metric name needs an exact label match "
                '(e.g. {job="x"}); better, name the metric'
            )


@dataclass
class PromClient:
    base_url: str
    http: HttpSession
    timeout_s: float = QUERY_TIMEOUT_S

    def _call(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        params = {**params, "timeout": f"{int(self.timeout_s)}s"}
        resp = bounded_get(self.http, self.base_url.rstrip("/") + path, params, self.timeout_s)
        try:
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Prometheus returned HTTP {resp.status_code}") from exc
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {body.get('errorType')}: {body.get('error')}")
        return body["data"]

    def range_query(
        self, promql: str, minutes: float = 30, step_s: int = 30, end: float | None = None
    ) -> dict[str, Any]:
        guard_promql(promql, minutes)
        end = end if end is not None else time.time()
        start = end - minutes * 60
        step = max(int(step_s), 1, math.ceil(minutes * 60 / MAX_POINTS))
        return self._call(
            "/api/v1/query_range",
            {"query": promql, "start": f"{start:.3f}", "end": f"{end:.3f}", "step": str(step)},
        )

    def instant_query(self, promql: str, at: float | None = None) -> dict[str, Any]:
        guard_promql(promql)
        params: dict[str, Any] = {"query": promql}
        if at is not None:
            params["time"] = f"{at:.3f}"
        return self._call("/api/v1/query", params)


def _fmt(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    return f"{value:.4g}"


def _labels(metric: dict[str, str]) -> str:
    metric = scrub_map(metric)  # e.g. ALERTS or kube_pod_labels carrying a fault label
    name = metric.get("__name__", "")
    rest = ",".join(f'{k}="{v}"' for k, v in sorted(metric.items()) if k != "__name__")
    return f"{name}{{{rest}}}"


def _downsample(values: list[float], n: int = DOWNSAMPLE_POINTS) -> list[float]:
    if len(values) <= n:
        return values
    stride = len(values) / n
    return [values[min(int(i * stride), len(values) - 1)] for i in range(n - 1)] + [values[-1]]


def summarize_range(data: dict[str, Any], step_s: int) -> str:
    series = data.get("result", [])
    if not series:
        return "no series matched (empty result)"
    lines = [f"{len(series)} series; step={step_s}s; values oldest→newest"]
    for s in series[:MAX_SERIES_SHOWN]:
        vals = [float(v) for _, v in s.get("values", [])]
        finite = [v for v in vals if math.isfinite(v)]
        lines.append(f"- {_labels(s.get('metric', {}))}")
        if not vals:
            lines.append("  (no samples)")
            continue
        first_ts = s["values"][0][0]
        last_ts = s["values"][-1][0]
        lo = _fmt(min(finite)) if finite else "NaN"
        hi = _fmt(max(finite)) if finite else "NaN"
        lines.append(
            f"  points={len(vals)} span={int(last_ts - first_ts)}s "
            f"min={lo} max={hi} last={_fmt(vals[-1])}"
        )
        lines.append("  series=[" + ", ".join(_fmt(v) for v in _downsample(vals)) + "]")
    if len(series) > MAX_SERIES_SHOWN:
        lines.append(
            f"... {len(series) - MAX_SERIES_SHOWN} more series omitted; "
            "aggregate (sum by/topk) or add label matchers to narrow"
        )
    return "\n".join(lines)


def summarize_instant(data: dict[str, Any]) -> str:
    rtype = data.get("resultType")
    result = data.get("result")
    if rtype in ("scalar", "string"):
        return f"{rtype}: {_fmt(float(result[1])) if rtype == 'scalar' else result[1]}"
    if not result:
        return "no series matched (empty result)"
    lines = [f"{len(result)} series ({rtype})"]
    for s in result[: MAX_SERIES_SHOWN * 2]:
        if "value" in s:
            lines.append(f"- {_labels(s.get('metric', {}))} = {_fmt(float(s['value'][1]))}")
        else:  # matrix from a range selector in an instant query
            vals = [float(v) for _, v in s.get("values", [])]
            lines.append(
                f"- {_labels(s.get('metric', {}))} points={len(vals)} "
                f"last={_fmt(vals[-1]) if vals else 'n/a'}"
            )
    if len(result) > MAX_SERIES_SHOWN * 2:
        lines.append(f"... {len(result) - MAX_SERIES_SHOWN * 2} more series omitted")
    return "\n".join(lines)
