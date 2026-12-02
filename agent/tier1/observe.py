"""Check Claude's predicted observations against telemetry and Kubernetes state, in code.

Each check returns `true`, `false` or `unknown`. Anything we cannot answer with confidence (a
backend error, no series, a service without spans, a window that hasn't started) is `unknown`,
never `false`: a missing answer must not count against a hypothesis.

Metric names and labels follow platform/manifests/monitoring/rules.yaml (OTel span_metrics
connector: traces_span_metrics_calls_total, traces_span_metrics_duration_milliseconds_bucket;
kube-state-metrics: kube_pod_container_status_restarts_total, kube_endpointslice_*,
kube_service_info).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from agent.tier1.model import (
    EndpointCount,
    ErrorRateAbove,
    LatencyP95Above,
    LogPattern,
    NoTraffic,
    ObjectFieldEquals,
    Observation,
    RestartsRising,
)

Verdict = Literal["true", "false", "unknown"]
NAMESPACE = "boutique"
MIN_WINDOW_S = 60
# Checks judge the CURRENT state over the recent window, like the alert rules' [2m]. A window
# reaching back to an early `after` mixes in pre-fault traffic: on the live gate (Sonnet,
# 2026-12-02) a blocked caller still showed 0.004 calls/s and the true cause was refuted.
RECENT_WINDOW_S = 120
RESTART_WINDOW_S = 600
# Services that emit no spans (rules.yaml, DependencyErrorRate): seen only through callers.
NO_SPANS = frozenset({"cartservice", "shippingservice", "adservice", "redis-cart"})
# Client span names: Go/Node services write "hipstershop.X/Method", Python ones (e.g.
# recommendationservice) "/hipstershop.X/Method" (live cluster, 2026-12-02); the regexes allow both.
GRPC_SERVICE = {
    "productcatalogservice": "ProductCatalogService",
    "currencyservice": "CurrencyService",
    "cartservice": "CartService",
    "recommendationservice": "RecommendationService",
    "shippingservice": "ShippingService",
    "checkoutservice": "CheckoutService",
    "adservice": "AdService",
    "paymentservice": "PaymentService",
    "emailservice": "EmailService",
}
READABLE_KINDS = frozenset(
    {
        "Pod",
        "Deployment",
        "ReplicaSet",
        "Service",
        "Endpoints",
        "EndpointSlice",
        "ConfigMap",
        "NetworkPolicy",
        "Node",
    }
)  # mcp_read get_resource; Secrets are refused


@dataclass(frozen=True)
class Lookup:
    status: Literal["ok", "not_found", "error"]
    obj: dict[str, Any] | None


@dataclass(frozen=True)
class CheckResult:
    verdict: Verdict
    detail: str
    query: str | None = None


class Telemetry(Protocol):
    def prom_instant(self, promql: str) -> list[dict[str, Any]] | None:
        """Instant vector as [{"metric": {...}, "value": float}], or None on a backend error."""

    def get_object(self, kind: str, name: str, namespace: str) -> Lookup: ...

    def now(self) -> datetime: ...


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def window_s(after: str, now: datetime) -> int | None:
    """Seconds of recent history to judge: min(time since `after`, 2 min), at least 60 s;
    None if `after` is in the future (nothing to judge yet)."""
    span = (now - _parse_ts(after)).total_seconds()
    if span <= 0:
        return None
    return int(max(MIN_WINDOW_S, min(RECENT_WINDOW_S, math.ceil(span))))


def _calls(sel: str, w: int) -> str:
    return f"sum(rate(traces_span_metrics_calls_total{{{sel}}}[{w}s]))"


def _error_rate_query(service: str, w: int) -> str | None:
    if service in NO_SPANS:
        grpc = GRPC_SERVICE.get(service)
        if grpc is None:
            return None
        sel = f'span_kind="SPAN_KIND_CLIENT",span_name=~"/?hipstershop[.]{grpc}/.*"'
    else:
        sel = f'span_kind="SPAN_KIND_SERVER",service_name="{service}"'
    errors = sel + ',status_code="STATUS_CODE_ERROR"'
    # No error series at all means zero errors; a zero denominator (no calls) gives NaN.
    return f"({_calls(errors, w)} or vector(0)) / {_calls(sel, w)}"


def _endpoint_query(service: str) -> str:
    """Ready endpoints of a Service, from the same EndpointSlice series ServiceNoEndpoints uses
    (rules.yaml). A Service that exists but has none gives 0 via kube_service_info; an
    unknown Service gives no series at all (unknown). Checked live on 2026-12-02."""
    ns = f'namespace="{NAMESPACE}"'
    slices = (
        f'count by (namespace, endpointslice) (kube_endpointslice_endpoints{{{ns},ready="true"}})'
        " * on (namespace, endpointslice) group_left max by (namespace, endpointslice) "
        f'(kube_endpointslice_labels{{{ns},label_kubernetes_io_service_name="{service}"}})'
    )
    return f'(sum({slices}) or on () (max(kube_service_info{{{ns},service="{service}"}}) * 0))'


def promql_for(obs: Observation, now: datetime) -> str | None:
    """The PromQL that answers `obs`, or None when Prometheus can't (or the window is empty)."""
    if isinstance(obs, RestartsRising):
        name = obs.deployment.replace(".", "[.]")
        pods = f'namespace="{NAMESPACE}",pod=~"{name}-[a-z0-9]+-[a-z0-9]+"'
        return (
            f"sum(increase(kube_pod_container_status_restarts_total{{{pods}}}"
            f"[{RESTART_WINDOW_S}s]))"
        )
    if isinstance(obs, EndpointCount):
        return _endpoint_query(obs.service)
    if not isinstance(obs, NoTraffic | ErrorRateAbove | LatencyP95Above):
        return None
    w = window_s(obs.after, now)
    if w is None:
        return None
    if isinstance(obs, ErrorRateAbove):
        return _error_rate_query(obs.service, w)
    if isinstance(obs, LatencyP95Above):
        if obs.service in NO_SPANS:
            return None
        sel = f'span_kind="SPAN_KIND_SERVER",service_name="{obs.service}"'
        return (
            "histogram_quantile(0.95, sum by (le) "
            f"(rate(traces_span_metrics_duration_milliseconds_bucket{{{sel}}}[{w}s])))"
        )
    grpc = GRPC_SERVICE.get(obs.to)
    if grpc is None or obs.from_ in NO_SPANS:
        return None
    sel = (
        f'span_kind="SPAN_KIND_CLIENT",service_name="{obs.from_}",'
        f'span_name=~"/?hipstershop[.]{grpc}/.*",status_code!="STATUS_CODE_ERROR"'
    )
    return _calls(sel, w)


def _scalar(samples: list[dict[str, Any]] | None) -> float | None:
    if not samples:
        return None
    value = float(samples[0].get("value", math.nan))
    return None if math.isnan(value) or math.isinf(value) else value


def _compare(obs: Observation, value: float) -> bool:
    if isinstance(obs, ErrorRateAbove):
        return value > obs.value
    if isinstance(obs, LatencyP95Above):
        return value > obs.ms
    if isinstance(obs, NoTraffic):
        return value == 0
    if isinstance(obs, EndpointCount):
        return int(value) == obs.equals
    return value > 0  # RestartsRising


def _check_prom(obs: Observation, t: Telemetry) -> CheckResult:
    query = promql_for(obs, t.now())
    if query is None:
        return CheckResult("unknown", "no query for this observation (no spans or future window)")
    value = _scalar(t.prom_instant(query))
    if value is None:
        return CheckResult("unknown", "no data or backend error", query)
    verdict: Verdict = "true" if _compare(obs, value) else "false"
    return CheckResult(verdict, f"value={value:.4g}", query)


_STEP = re.compile(r"^([A-Za-z0-9_.\-/]+?)((?:\[[^\]]+\])*)$")
_MISSING = object()


def _index(node: Any, selector: str) -> Any:
    if selector.isdigit():
        i = int(selector)
        return node[i] if isinstance(node, list) and i < len(node) else _MISSING
    key, sep, want = selector.partition("=")
    if not sep or not isinstance(node, list):
        return _MISSING
    return next((x for x in node if isinstance(x, dict) and str(x.get(key)) == want), _MISSING)


def get_path(obj: Any, path: str) -> Any:
    """Dotted path with `[i]` and `[key=value]` list selectors; `_MISSING` if absent."""
    node = obj
    for step in path.split("."):
        match = _STEP.match(step)
        if match is None or not isinstance(node, dict) or match.group(1) not in node:
            return _MISSING
        node = node[match.group(1)]
        for selector in re.findall(r"\[([^\]]+)\]", match.group(2)):
            node = _index(node, selector)
            if node is _MISSING:
                return _MISSING
    return node


def _parent_exists(obj: Any, path: str) -> bool:
    """True if everything but the last step of `path` resolves to a container."""
    if path.endswith("]"):
        parent = path[: path.rindex("[")]
        return isinstance(get_path(obj, parent), list)
    head, dot, _ = path.rpartition(".")
    return isinstance(get_path(obj, head) if dot else obj, dict)


def _as_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True)
    return str(value).strip()


def _check_object(obs: ObjectFieldEquals, t: Telemetry) -> CheckResult:
    if obs.object_kind not in READABLE_KINDS:
        return CheckResult("unknown", f"{obs.object_kind} is not readable")
    found = t.get_object(obs.object_kind, obs.name, NAMESPACE)
    if found.status == "error":
        return CheckResult("unknown", "object lookup failed")
    if found.status == "not_found" or found.obj is None:
        return CheckResult("unknown", "object not found (name may be wrong)")
    value = get_path(found.obj, obs.path)
    if value is _MISSING:
        if _parent_exists(found.obj, obs.path):
            return CheckResult("false", "field not set")
        return CheckResult("unknown", "path does not exist on this object")
    actual = _as_text(value)
    verdict: Verdict = "true" if actual == obs.value.strip() else "false"
    return CheckResult(verdict, f"actual={actual[:80]}")


def check(obs: Observation, t: Telemetry) -> CheckResult:
    try:
        if isinstance(obs, ObjectFieldEquals):
            return _check_object(obs, t)
        if isinstance(obs, LogPattern):
            return CheckResult("unknown", "no log template index yet (Abhinav's templates)")
        return _check_prom(obs, t)
    except Exception as exc:  # a broken backend answer must not abort the investigation
        return CheckResult("unknown", f"check error: {type(exc).__name__}")


class RecordedTelemetry:
    """Replays recorded answers: {"now", "prom": {query: samples|null}, "objects": {...}}."""

    def __init__(self, path: Path) -> None:
        doc = json.loads(path.read_text(encoding="utf-8"))
        self._now = _parse_ts(doc["now"])
        self._prom: dict[str, Any] = doc.get("prom", {})
        self._objects: dict[str, Any] = doc.get("objects", {})

    def prom_instant(self, promql: str) -> list[dict[str, Any]] | None:
        return self._prom.get(promql, [])

    def get_object(self, kind: str, name: str, namespace: str) -> Lookup:
        obj = self._objects.get(f"{kind}/{namespace}/{name}")
        return Lookup("ok", obj) if obj is not None else Lookup("not_found", None)

    def now(self) -> datetime:
        return self._now
