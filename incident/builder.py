"""Build incident.json from the reader account, Jaeger, Prometheus and Git.

Collects pod status, events, log pointers (never log text), trace pointers, recent manifest
commits and per-service spanmetrics peaks (error ratio, p95 latency) for the incident window.
Every section is collected independently: a backend failure leaves that section empty (metrics:
absent) and is recorded in ``meta["errors"]``, so an incident is still written.
Nothing here reads ``faults/``, ``.secrets/`` or any ground truth.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import jsonschema

from mcp_read import kube as k
from mcp_read.gitread import MANIFESTS_DIR, GitReader
from mcp_read.jaeger import JaegerClient, is_telemetry_noise, trace_summary
from mcp_read.kube import KubeReader
from mcp_read.paths import CONTRACTS_DIR
from mcp_read.prom import MAX_POINTS, MAX_RANGE_MINUTES, PromClient
from mcp_read.timeutil import iso, parse_ts
from verdict_common.cluster import kube_context

log = logging.getLogger("incident")

SCHEMA_VERSION = "1.1"
WINDOW_LEAD = timedelta(minutes=5)
COMMITS_LEAD = timedelta(hours=1)
MAX_ERROR_TRACES = 20
SLOWEST_TRACES = 5
SLOW_SEARCH_DEPTH = 100
MAX_PODS = 60
MAX_EVENTS = 300
MAX_COMMITS = 50
# Bounds so a noisy alert batch can't turn one build into thousands of backend calls.
MAX_NAMESPACES = 5
MAX_TRACE_SERVICES = 10
BUILD_DEADLINE_S = 60.0
# Spanmetrics peaks: the two queries of docs/platform/metrics.md (what HighErrorRate and
# HighLatencyP95 use), as a range query over the incident window.
ERROR_RATE_QUERY = (
    'sum by (service_name) (rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER",'
    'status_code="STATUS_CODE_ERROR"}[2m])) / sum by (service_name) '
    '(rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}[2m]))'
)
LATENCY_P95_QUERY = (
    "histogram_quantile(0.95, sum by (service_name, le) "
    '(rate(traces_span_metrics_duration_milliseconds_bucket{span_kind="SPAN_KIND_SERVER"}[2m])))'
)
METRICS_STEP_S = 15
MAX_METRIC_SERVICES = 30
# Alert labels that name a workload (deployment, service, pod ...) rather than a scrape target.
WORKLOAD_LABELS = (
    "deployment",
    "service",
    "service_name",
    "app",
    "workload",
    "pod",
    "container_name",
    "destination_workload",
)


@dataclass
class Sources:
    kube: KubeReader | None
    jaeger: JaegerClient | None
    git: GitReader | None
    context: str = field(default_factory=kube_context)  # kind-verdict, or this slot's
    default_namespace: str = "boutique"
    prom: PromClient | None = None  # None: the snapshot carries no `metrics`


@lru_cache(maxsize=1)
def _validator() -> jsonschema.Draft202012Validator:
    schema = json.loads((CONTRACTS_DIR / "incident.schema.json").read_text())
    # Same format checking as verdict_common.runlog (date-time etc.).
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


def validate_incident(incident: dict[str, Any]) -> list[str]:
    """Schema errors as readable strings (empty list means valid)."""
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in _validator().iter_errors(incident)
    ]


def _namespaces(alerts: list[dict[str, Any]], default: str) -> list[str]:
    found = set()
    for a in alerts:
        ns = a["labels"].get("namespace")
        try:
            found.add(k.validate_namespace(ns)) if ns else None
        except ValueError:
            log.warning("ignoring invalid namespace label %r", ns)
    ordered = sorted(found, key=lambda ns: (ns != default, ns)) or [default]
    if len(ordered) > MAX_NAMESPACES:
        log.warning("alerts name %d namespaces; using the first %d", len(ordered), MAX_NAMESPACES)
    return ordered[:MAX_NAMESPACES]


def _named_workloads(alerts: list[dict[str, Any]]) -> set[str]:
    return {a["labels"][key] for a in alerts for key in WORKLOAD_LABELS if a["labels"].get(key)}


def _restarted_in_window(containers: list[dict[str, Any]], start: datetime) -> bool:
    for c in containers:
        if c["state"].get("waiting", {}).get("reason") == "CrashLoopBackOff":
            return True
        finished = parse_ts(c["last_state"].get("terminated", {}).get("finishedAt"))
        if c["restart_count"] > 0 and finished and finished >= start:
            return True
    return False


CONDITION_STATUSES = ("True", "False", "Unknown")
TRACE_ID = re.compile(r"^[0-9a-f]{16,32}$")


def _condition(c: dict[str, Any]) -> dict[str, Any]:
    status = c.get("status")
    return {
        "type": str(c.get("type", "")),
        "status": status if status in CONDITION_STATUSES else "Unknown",
        "reason": c.get("reason"),
        "message": c.get("message"),
    }


def _collect_pods(
    kube: KubeReader,
    namespaces: list[str],
    named: set[str],
    start: datetime,
    out_of_time: Callable[[], bool] = lambda: False,
) -> tuple[list[dict[str, Any]], set[str], bool]:
    """Pods worth looking at, the owning workloads of the unhealthy ones, and whether the build
    deadline cut the namespace loop short."""
    pods, unhealthy_owners = [], set()
    partial = False
    for ns in namespaces:
        if out_of_time():
            log.warning("build deadline reached; pods from %s on skipped", ns)
            partial = True
            break
        owners = k.replicaset_owners(kube.list_objects("ReplicaSet", ns))
        for raw in kube.list_objects("Pod", ns):
            meta = raw.get("metadata", {})
            owner = k.pod_owner(raw, owners)
            owner_name = owner["name"] if owner else None
            containers = k.pod_containers(raw)
            healthy = k.pod_phase(raw) == "Running" and k.pod_ready(raw)
            restarted = _restarted_in_window(containers, start)
            is_named = bool(
                named & {owner_name, meta.get("name"), (meta.get("labels") or {}).get("app")}
            )
            if not (is_named or restarted or not healthy):
                continue
            if (restarted or not healthy) and owner_name:
                unhealthy_owners.add(owner_name)
            # Pods of the workload the alert names first, then other unhealthy ones.
            priority = (not is_named, healthy and not restarted)
            pods.append(
                {
                    "_priority": priority,
                    "namespace": ns,
                    "name": meta.get("name", ""),
                    "owner": owner,
                    "phase": k.pod_phase(raw),
                    "node": raw.get("spec", {}).get("nodeName"),
                    "conditions": [
                        _condition(c) for c in raw.get("status", {}).get("conditions") or []
                    ],
                    "containers": containers,
                }
            )
    # Cap by relevance (named and unhealthy first), then present in a stable name order.
    kept = sorted(pods, key=lambda p: (p["_priority"], p["namespace"], p["name"]))[:MAX_PODS]
    kept = [{k_: v for k_, v in p.items() if k_ != "_priority"} for p in kept]
    return sorted(kept, key=lambda p: (p["namespace"], p["name"])), unhealthy_owners, partial


def _log_pointers(pods: list[dict[str, Any]], since: str, until: str) -> list[dict[str, Any]]:
    out = []
    for p in pods:
        for c in p["containers"]:
            base = {
                "namespace": p["namespace"],
                "pod": p["name"],
                "container": c["name"],
                "since": since,
                "until": until,
            }
            out.append({**base, "previous": False})
            if c["restart_count"] > 0:
                out.append({**base, "previous": True})
    return out


def _collect_events(
    kube: KubeReader,
    namespaces: list[str],
    start: datetime,
    out_of_time: Callable[[], bool] = lambda: False,
) -> tuple[list[dict[str, Any]], bool]:
    """Deduplicated events, and whether the build deadline cut the namespace loop short."""
    events = []
    partial = False
    for ns in namespaces:
        if out_of_time():
            log.warning("build deadline reached; events from %s on skipped", ns)
            partial = True
            break
        events.extend(k.normalize_events(kube.list_objects("Event", ns), since=start))
    events.sort(key=lambda e: e["ts"])
    return events[-MAX_EVENTS:], partial


def _collect_traces(
    jaeger: JaegerClient,
    services: set[str],
    start: datetime,
    end: datetime,
    out_of_time: Callable[[], bool] = lambda: False,
) -> tuple[list[dict[str, Any]], int, bool]:
    """``(pointers, dropped, partial)``; ``partial`` means the build deadline cut it short."""
    """Error and slowest traces for the affected services and their direct callers.

    Callers are resolved for every affected service, including ones that emit no traces of
    their own (cartservice on P1's cluster): their callers' traces still show the failure."""
    known = set(jaeger.services())
    lookback = (end - start).total_seconds()
    targets = services & known
    for svc in sorted(services)[:MAX_TRACE_SERVICES]:
        if out_of_time():
            break
        targets.update(c for c in jaeger.callers(svc, end.timestamp(), lookback) if c in known)
    if len(targets) > MAX_TRACE_SERVICES:
        log.warning("%d trace services; keeping %d", len(targets), MAX_TRACE_SERVICES)
        targets = set(sorted(targets)[:MAX_TRACE_SERVICES])
    pointers: dict[str, dict[str, Any]] = {}
    dropped = 0

    def add(service: str, summary: dict[str, Any], error: bool) -> None:
        nonlocal dropped
        trace_id = str(summary.get("trace_id", "")).lower()
        if not TRACE_ID.match(trace_id):  # one odd id must not invalidate the incident
            dropped += 1
            log.warning("dropping trace pointer with unexpected id %r", trace_id[:40])
            return
        if summary.get("spans") and trace_id not in pointers:
            pointers[trace_id] = {
                "service": service,
                "trace_id": trace_id,
                "error": error,
                "start": summary["start"],
                "duration_ms": summary["duration_ms"],
            }

    def summaries(svc: str, limit: int, errors_only: bool = False) -> list[dict[str, Any]]:
        found = jaeger.search(svc, start.timestamp(), end.timestamp(), limit, errors_only)
        return [s for s in map(trace_summary, found) if not is_telemetry_noise(s)]

    partial = False
    for svc in sorted(targets):
        if out_of_time():
            partial = True  # keep what was gathered
            break
        for s in summaries(svc, MAX_ERROR_TRACES * 2, errors_only=True)[:MAX_ERROR_TRACES]:
            add(svc, s, True)
        recent = summaries(svc, SLOW_SEARCH_DEPTH)
        for s in sorted(recent, key=lambda s: s.get("duration_ms", 0), reverse=True)[
            :SLOWEST_TRACES
        ]:
            add(svc, s, s.get("error_spans", 0) > 0)
    return list(pointers.values()), dropped, partial


Peak = tuple[float | None, str | None]  # (value, UTC time of its first occurrence)


def _peaks(data: dict[str, Any]) -> dict[str, Peak]:
    """Per service_name, the window's maximum and when it first occurred.

    NaN samples are no data. A service whose samples are all NaN had no traffic and is left
    out. An infinite sample makes the peak unknown (None): any finite number would understate it.
    """
    peaks: dict[str, Peak] = {}
    for series in data.get("result", []):
        service = (series.get("metric") or {}).get("service_name")
        if not service:
            continue
        best: tuple[float, float] | None = None
        infinite = False
        for ts, raw in series.get("values", []):
            value = float(raw)
            if math.isnan(value):
                continue
            if math.isinf(value):
                infinite = True
            elif best is None or value > best[0]:
                best = (value, float(ts))
        if infinite:
            peaks[service] = (None, None)
        elif best is not None:
            peaks[service] = (best[0], iso(datetime.fromtimestamp(best[1], UTC)))
    return peaks


def _collect_metrics(prom: PromClient, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """One item per service with server-span traffic in the window (latest 6h of it at most).

    A service with traffic but no error spans has no ratio series, so its error rate is null
    (no data), like a ratio that is NaN at every step."""
    minutes = min(max((end - start).total_seconds() / 60, 1.0), MAX_RANGE_MINUTES)
    step = max(METRICS_STEP_S, math.ceil(minutes * 60 / MAX_POINTS))  # what range_query uses
    errors, latency = (
        _peaks(prom.range_query(q, minutes=minutes, step_s=step, end=end.timestamp()))
        for q in (ERROR_RATE_QUERY, LATENCY_P95_QUERY)
    )
    services = sorted(set(errors) | set(latency))
    if len(services) > MAX_METRIC_SERVICES:
        log.warning("%d services with spanmetrics; keeping %d", len(services), MAX_METRIC_SERVICES)
    items = []
    for svc in services[:MAX_METRIC_SERVICES]:
        rate, rate_at = errors.get(svc, (None, None))
        p95, p95_at = latency.get(svc, (None, None))
        items.append(
            {
                "service": svc,
                "error_rate_peak": None if rate is None else round(min(max(rate, 0.0), 1.0), 6),
                "error_rate_peak_at": rate_at,
                "latency_p95_peak_ms": None if p95 is None else round(max(p95, 0.0), 3),
                "latency_p95_peak_at": p95_at,
                "step_s": step,
                "source": "spanmetrics",
            }
        )
    return items


def build_incident(
    incident_id: str, alerts: list[dict[str, Any]], sources: Sources, now: datetime
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(incident, meta)``; ``meta`` holds per-section errors, counts and latency."""
    started = time.monotonic()
    errors: dict[str, str] = {}
    starts = [parse_ts(a["starts_at"]) for a in alerts if a.get("starts_at")]
    start = min([s for s in starts if s] or [now]) - WINDOW_LEAD
    since, until = iso(start), iso(now)
    namespaces = _namespaces(alerts, sources.default_namespace)
    named = _named_workloads(alerts)

    def out_of_time() -> bool:
        return time.monotonic() - started >= BUILD_DEADLINE_S

    def section(name: str, fn: Callable[[], Any], default: Any, required: bool = False) -> Any:
        if out_of_time() and not required:
            errors[name] = f"skipped: build deadline of {BUILD_DEADLINE_S:.0f}s reached"
            log.error("incident %s: %s %s", incident_id, name, errors[name])
            return default
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one backend must not sink the incident
            errors[name] = f"{type(exc).__name__}: {exc}"[:300]
            log.error("incident %s: could not collect %s: %s", incident_id, name, exc)
            return default

    def need(backend: Any, what: str) -> Any:
        if backend is None:
            raise RuntimeError(f"{what} not configured")
        return backend

    # First what the incident can't be valid without (fast: one list per namespace and a
    # local git rev-parse), then the optional, slower evidence under the build deadline.
    deployed = section(
        "deployed_sha",
        lambda: k.deployed_commit(need(sources.kube, "kube"), namespaces),
        None,
        required=True,
    )
    # The commit the cluster runs. Without Git, the sync stamp itself is the best answer; with
    # neither, manifests_head stays null and the incident fails validation (loudly, not emitted).
    head = (
        section(
            "manifests_head",
            lambda: need(sources.git, "git").resolve_ref(deployed),
            None,
            required=True,
        )
        or deployed
    )
    commits = section(
        "recent_commits",
        lambda: need(sources.git, "git").log(
            MANIFESTS_DIR,
            since=start - COMMITS_LEAD,
            limit=MAX_COMMITS,
            ref=need(head, "manifests head"),
        ),
        [],
    )
    pods, unhealthy, partial_pods = section(
        "pods",
        lambda: _collect_pods(need(sources.kube, "kube"), namespaces, named, start, out_of_time),
        ([], set(), False),
    )
    if partial_pods:
        errors["pods"] = f"partial: build deadline of {BUILD_DEADLINE_S:.0f}s reached"
    events, partial_events = section(
        "events",
        lambda: _collect_events(need(sources.kube, "kube"), namespaces, start, out_of_time),
        ([], False),
    )
    if partial_events:
        errors["events"] = f"partial: build deadline of {BUILD_DEADLINE_S:.0f}s reached"
    # Before traces: two bounded queries that the trace search must not starve.
    metrics = (
        section("metrics", lambda: _collect_metrics(sources.prom, start, now), None)
        if sources.prom is not None
        else None
    )
    traces, dropped_traces, partial_traces = section(
        "trace_pointers",
        lambda: _collect_traces(
            need(sources.jaeger, "jaeger"), named | unhealthy, start, now, out_of_time
        ),
        ([], 0, False),
    )
    if partial_traces:
        errors["trace_pointers"] = f"partial: build deadline of {BUILD_DEADLINE_S:.0f}s reached"
    incident = {
        "schema_version": SCHEMA_VERSION,
        "incident_id": incident_id,
        "created_at": until,
        "window": {"start": since, "end": until},
        "alerts": alerts,
        "pods": pods,
        "events": events,
        "log_pointers": _log_pointers(pods, since, until),
        "trace_pointers": traces,
        "recent_commits": commits,
        "cluster": {"context": sources.context, "manifests_head": head},
    }
    if metrics is not None:  # absent: not collected (no Prometheus, or the query failed)
        incident["metrics"] = metrics
    meta = {
        "errors": errors,
        "namespaces": namespaces,
        "counts": {
            key: len(incident[key])
            for key in (
                "alerts",
                "pods",
                "events",
                "log_pointers",
                "trace_pointers",
                "recent_commits",
                "metrics",
            )
            if key in incident
        },
        "dropped": {"trace_pointers": dropped_traces},
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
    }
    return incident, meta
