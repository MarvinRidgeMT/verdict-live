"""Check each human claim against telemetry. Deterministic rules, no LLM.

Results: ``confirmed`` (the data shows it), ``contradicted`` (the data we have shows the
opposite) or ``unverifiable`` (no data, no service, a reader error, or the numbers fall between
the healthy and broken thresholds). Every query or read writes one run-log line through
``ctx.log`` and its evidence id is cited by the result.

Thresholds are the alert rules' (docs/platform/metrics.md): error ratio > 5 % and p95 > 100 ms
are broken. "Healthy enough to contradict" is stricter: error ratio < 1 % with traffic, p95 <
50 ms (the slowest healthy service measured 31 ms).
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from evidence.human.claims import Claim
from evidence.human.services import TRACED
from evidence.human.telemetry import Kube, Prom

NAMESPACE = "boutique"
STEP_S = 15
ERROR_BROKEN, ERROR_HEALTHY = 0.05, 0.01
P95_BROKEN_MS, P95_HEALTHY_MS = 100.0, 50.0
DEFAULT_LOOKBACK = timedelta(minutes=15)
SYMPTOM_LEAD = timedelta(minutes=5)
ONSET_LOOKBACK = timedelta(minutes=30)
ONSET_MIN_TOLERANCE_S = 600
COMMIT_LEAD = timedelta(hours=1)
ACTION_LEAD = timedelta(minutes=10)
ACTION_DEFAULT_LOOKBACK = timedelta(hours=1)
ACTION_LAG = timedelta(minutes=2)
RS_MIN_AGE = timedelta(seconds=60)
MAX_WINDOW = timedelta(hours=6)
SYNC_MANAGERS = frozenset({"verdict-sync", "kube-controller-manager", "kubelet", "kube-scheduler"})
UNTRACED_RPC = {
    "cartservice": "CartService",
    "shippingservice": "ShippingService",
    "adservice": "AdService",
}
_RESTART_VERB = re.compile(
    r"\b(?:restart\w*|bounc\w*|kill\w*|delet\w*|cycl\w*|kick\w*)\b", re.IGNORECASE
)
_SCOPE_ALL = re.compile(
    r"\b(?:everyone|every\s+user|all\s+users|whole\s+site|entire\s+site|everything)\b", re.I
)
_SCOPE_ONLY = re.compile(r"\b(?:only|just)\b", re.IGNORECASE)

# log(tool, args, ok, summary, latency_ms) -> evidence_id
LogFn = Callable[..., str]


@dataclass(frozen=True)
class CheckResult:
    claim_id: str
    result: str
    method: str
    observed: dict[str, Any]
    reason: str
    evidence_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "result": self.result,
            "method": self.method,
            "observed": self.observed,
            "reason": self.reason,
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass
class CheckContext:
    prom: Prom
    kube: Kube
    incident: dict[str, Any] | None
    window: tuple[datetime, datetime]
    log: LogFn
    _kube_cache: dict[str, tuple[list[dict], str]] = field(default_factory=dict)


class _Reads:
    """Per-claim reader wrapper: logs every read and collects evidence ids."""

    def __init__(self, ctx: CheckContext) -> None:
        self.ctx, self.evidence_ids = ctx, []

    def prom(self, promql: str, start: datetime, end: datetime) -> list[dict]:
        args = {"promql": promql, "start": _iso(start), "end": _iso(end), "step_s": STEP_S}
        started = time.perf_counter()
        try:
            result = self.ctx.prom.range(promql, start, end, STEP_S)
        except Exception as exc:
            self.evidence_ids.append(self._log("promql", args, False, _err(exc), started))
            raise
        self.evidence_ids.append(self._log("promql", args, True, f"{len(result)} series", started))
        return result

    def _log(self, tool: str, args: dict, ok: bool, summary: str, started: float) -> str:
        latency_ms = round((time.perf_counter() - started) * 1000, 3)
        return self.ctx.log(tool, args, ok, summary, latency_ms=latency_ms)

    def kube(self, kind: str) -> list[dict]:
        if kind in self.ctx._kube_cache:
            items, evidence_id = self.ctx._kube_cache[kind]
            self.evidence_ids.append(evidence_id)
            return items
        args = {"kind": kind, "namespace": NAMESPACE}
        started = time.perf_counter()
        try:
            items = self.ctx.kube.get(kind, NAMESPACE)
        except Exception as exc:
            self.evidence_ids.append(self._log("kube_get", args, False, _err(exc), started))
            raise
        evidence_id = self._log("kube_get", args, True, f"{len(items)} {kind}", started)
        self.ctx._kube_cache[kind] = (items, evidence_id)
        self.evidence_ids.append(evidence_id)
        return items


# -- helpers ---------------------------------------------------------------------------------


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _err(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _points(result: list[dict]) -> dict[float, float]:
    """Sum all series per timestamp (queries aggregate already; this is defensive)."""
    out: dict[float, float] = {}
    for s in result:
        for ts, raw in s.get("values", []):
            v = _num(raw)
            if math.isfinite(v):
                out[float(ts)] = out.get(float(ts), 0.0) + v
    return out


def _by_label(result: list[dict], label: str) -> dict[str, dict[float, float]]:
    out: dict[str, dict[float, float]] = {}
    for s in result:
        name = s.get("metric", {}).get(label, "")
        out[name] = _points([s])
    return out


def _r(value: float | None) -> float | None:
    return None if value is None else float(f"{value:.4g}")


def _span_selector(service: str, kind_only: bool = False) -> str | None:
    if service in TRACED:
        return f'span_kind="SPAN_KIND_SERVER",service_name="{service}"'
    if service in UNTRACED_RPC:
        return f'span_kind="SPAN_KIND_CLIENT",span_name=~"hipstershop[.]{UNTRACED_RPC[service]}/.*"'
    return None


def _symptom_window(claim: Claim, ctx: CheckContext) -> tuple[datetime, datetime]:
    said = _parse(claim.said_at) or ctx.window[1]
    start = _parse(claim.time_start)
    end = _parse(claim.time_end) or said
    start = start - SYMPTOM_LEAD if start else end - DEFAULT_LOOKBACK
    if end - start < timedelta(minutes=1):
        start = end - timedelta(minutes=1)
    return max(start, end - MAX_WINDOW), end


# -- signals ---------------------------------------------------------------------------------


@dataclass
class _Errors:
    max_ratio: float | None
    mean_rps: float | None
    first_broken: float | None


def _errors(reads: _Reads, service: str, start: datetime, end: datetime) -> _Errors | None:
    sel = _span_selector(service)
    if sel is None:
        return None
    rate = f"rate(traces_span_metrics_calls_total{{{sel}{{err}}}}[2m])"
    err_q = "sum(" + rate.replace("{err}", ',status_code="STATUS_CODE_ERROR"') + ")"
    total_q = "sum(" + rate.replace("{err}", "") + ")"
    errs = _points(reads.prom(err_q, start, end))
    totals = _points(reads.prom(total_q, start, end))
    ratios = [(ts, errs.get(ts, 0.0) / t) for ts, t in sorted(totals.items()) if t > 0]
    if not totals:
        return _Errors(None, None, None)
    mean_rps = sum(totals.values()) / len(totals)
    first = next((ts for ts, r in ratios if r > ERROR_BROKEN), None)
    return _Errors(max((r for _, r in ratios), default=None), mean_rps, first)


def _p95(
    reads: _Reads, service: str, start: datetime, end: datetime
) -> tuple[float | None, float | None]:
    sel = _span_selector(service)
    if sel is None:
        return None, None
    q = (
        "histogram_quantile(0.95, sum by (le) "
        f"(rate(traces_span_metrics_duration_milliseconds_bucket{{{sel}}}[2m])))"
    )
    points = _points(reads.prom(q, start, end))
    if not points:
        return None, None
    first = next((ts for ts, v in sorted(points.items()) if v > P95_BROKEN_MS), None)
    return max(points.values()), first


def _pod_signal(
    reads: _Reads, query: str, start: datetime, end: datetime
) -> tuple[float | None, float | None]:
    points = _points(reads.prom(query, start, end))
    if not points:
        return None, None
    first = next((ts for ts, v in sorted(points.items()) if v > 0), None)
    return max(points.values()), first


def _crashloop(reads: _Reads, service: str, start: datetime, end: datetime):
    q = (
        "max(kube_pod_container_status_waiting_reason"
        f'{{namespace="{NAMESPACE}",reason="CrashLoopBackOff",pod=~"{service}-.*"}})'
    )
    return _pod_signal(reads, q, start, end)


def _restarts(reads: _Reads, service: str, start: datetime, end: datetime):
    q = (
        "sum(increase(kube_pod_container_status_restarts_total"
        f'{{namespace="{NAMESPACE}",pod=~"{service}-.*"}}[2m]))'
    )
    return _pod_signal(reads, q, start, end)


# -- checks per kind -------------------------------------------------------------------------


def _result(claim: Claim, reads: _Reads, result: str, method: str, observed: dict, reason: str):
    return CheckResult(
        claim.claim_id, result, method, observed, reason[:300], list(reads.evidence_ids)
    )


def _check_symptom(claim: Claim, ctx: CheckContext, reads: _Reads) -> CheckResult:
    service = claim.service
    start, end = _symptom_window(claim, ctx)
    obs: dict[str, Any] = {"service": service, "window": [_iso(start), _iso(end)]}
    metric = claim.metric or "availability"
    if metric == "latency_p95":
        p95, _ = _p95(reads, service, start, end)
        obs["max_p95_ms"] = _r(p95)
        if p95 is None:
            return _result(claim, reads, "unverifiable", "p95", obs, "no latency samples")
        if p95 > P95_BROKEN_MS:
            return _result(claim, reads, "confirmed", "p95", obs, f"p95 {p95:.0f} ms > 100 ms")
        if p95 < P95_HEALTHY_MS:
            return _result(claim, reads, "contradicted", "p95", obs, f"p95 stayed {p95:.0f} ms")
        return _result(claim, reads, "unverifiable", "p95", obs, "p95 between 50 and 100 ms")
    if metric == "restarts":
        crash, _ = _crashloop(reads, service, start, end)
        restarts, _ = _restarts(reads, service, start, end)
        obs.update(crashloop=bool(crash), max_restarts_2m=_r(restarts))
        if crash or (restarts or 0) > 0:
            return _result(
                claim, reads, "confirmed", "restarts", obs, "pod restarting or in CrashLoopBackOff"
            )
        if crash is None and restarts is None:
            return _result(
                claim, reads, "unverifiable", "restarts", obs, "no pod metrics for service"
            )
        return _result(
            claim, reads, "contradicted", "restarts", obs, "no restarts, no CrashLoopBackOff"
        )
    errors = _errors(reads, service, start, end)
    if errors is not None:
        obs.update(max_error_ratio=_r(errors.max_ratio), mean_rps=_r(errors.mean_rps))
    crash = None
    if metric == "availability":
        crash, _ = _crashloop(reads, service, start, end)
        obs["crashloop"] = bool(crash)
    method = "error_ratio" if metric == "error_rate" else "availability"
    if errors and errors.max_ratio is not None:
        if errors.max_ratio > ERROR_BROKEN:
            return _result(
                claim,
                reads,
                "confirmed",
                method,
                obs,
                f"error ratio peaked at {errors.max_ratio:.1%}",
            )
        if errors.max_ratio < ERROR_HEALTHY and (errors.mean_rps or 0) > 0:
            note = "; a pod is crashlooping but requests are served" if crash else ""
            return _result(
                claim,
                reads,
                "contradicted",
                method,
                obs,
                f"error ratio stayed under 1% at {errors.mean_rps:.2g} req/s{note}",
            )
        if (errors.mean_rps or 0) > 0:
            return _result(
                claim, reads, "unverifiable", method, obs, "error ratio between 1% and 5%"
            )
    if crash:
        return _result(
            claim, reads, "confirmed", method, obs, "no request data; pod in CrashLoopBackOff"
        )
    return _result(claim, reads, "unverifiable", method, obs, "no request traffic in the window")


def _onset_from_alerts(ctx: CheckContext, service: str | None) -> datetime | None:
    starts = []
    for alert in (ctx.incident or {}).get("alerts", []):
        labels = alert.get("labels") or {}
        named = {labels.get("service"), labels.get("service_name"), labels.get("deployment")}
        pod = labels.get("pod") or ""
        if service is None or service in named or pod.startswith(f"{service}-"):
            moment = _parse(alert.get("starts_at"))
            if moment:
                starts.append(moment)
    return min(starts) if starts else None


def _check_time(claim: Claim, ctx: CheckContext, reads: _Reads) -> CheckResult:
    claimed = _parse(claim.time_start)
    said = _parse(claim.said_at) or ctx.window[1]
    obs: dict[str, Any] = {"service": claim.service, "claimed": claim.time_start}
    if claimed is None:
        return _result(claim, reads, "unverifiable", "onset", obs, "no time to compare")
    start, end = claimed - ONSET_LOOKBACK, said
    firsts: list[float] = []
    services = [claim.service] if claim.service else ["frontend"]
    for svc in services:
        errors = _errors(reads, svc, start, end)
        if errors and errors.first_broken:
            firsts.append(errors.first_broken)
        for signal in (_p95, _crashloop):
            _, first = signal(reads, svc, start, end)
            if first:
                firsts.append(first)
    metric_onset = datetime.fromtimestamp(min(firsts), UTC) if firsts else None
    alert_onset = _onset_from_alerts(ctx, claim.service)
    candidates = [(t, src) for t, src in ((metric_onset, "metrics"), (alert_onset, "alert")) if t]
    if not candidates:
        return _result(claim, reads, "unverifiable", "onset", obs, "no symptom onset found")
    onset, source = min(candidates)
    tolerance = max(claim.time_precision_s or 0, ONSET_MIN_TOLERANCE_S)
    delta = (onset - claimed).total_seconds()
    obs.update(onset=_iso(onset), onset_source=source, delta_s=round(delta), tolerance_s=tolerance)
    if abs(delta) <= tolerance:
        return _result(claim, reads, "confirmed", "onset", obs, f"onset {_iso(onset)} ({source})")
    return _result(
        claim,
        reads,
        "contradicted",
        "onset",
        obs,
        f"onset was {_iso(onset)} ({source}), {abs(delta) / 60:.0f} min off",
    )


def _check_scope(claim: Claim, ctx: CheckContext, reads: _Reads) -> CheckResult:
    everyone, only = _SCOPE_ALL.search(claim.quote), _SCOPE_ONLY.search(claim.quote)
    obs: dict[str, Any] = {"service": claim.service}
    if not everyone and not (only and claim.service):
        return _result(
            claim, reads, "unverifiable", "scope", obs, "no per-user telemetry for this scope"
        )
    start, end = _symptom_window(claim, ctx)
    base = 'traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"%s}'
    err_sel = base % ',status_code="STATUS_CODE_ERROR"'
    errs = _by_label(
        reads.prom(
            f"sum by (service_name) (rate({err_sel}[2m]))",
            start,
            end,
        ),
        "service_name",
    )
    totals = _by_label(
        reads.prom(f"sum by (service_name) (rate({base % ''}[2m]))", start, end), "service_name"
    )
    affected = sorted(
        svc
        for svc, pts in totals.items()
        if any(t > 0 and errs.get(svc, {}).get(ts, 0.0) / t > ERROR_BROKEN for ts, t in pts.items())
    )
    obs["affected"] = affected
    if not totals:
        return _result(claim, reads, "unverifiable", "scope", obs, "no request traffic")
    if everyone:
        if "frontend" in affected:
            return _result(
                claim, reads, "confirmed", "scope", obs, "frontend errors reach every user"
            )
        return _result(
            claim, reads, "contradicted", "scope", obs, "frontend error ratio stayed under 5%"
        )
    allowed = {claim.service, "frontend"}
    if claim.service in affected and set(affected) <= allowed:
        return _result(claim, reads, "confirmed", "scope", obs, f"only {claim.service} affected")
    return _result(
        claim, reads, "contradicted", "scope", obs, f"affected services: {affected or 'none'}"
    )


def _short_name(service: str) -> str:
    return service.removesuffix("service") or service


def _check_cause(claim: Claim, ctx: CheckContext, reads: _Reads) -> CheckResult:
    service = claim.service
    said = _parse(claim.said_at) or ctx.window[1]
    since = ctx.window[0] - COMMIT_LEAD
    obs: dict[str, Any] = {"service": service, "since": _iso(since)}
    errors: list[str] = []
    commits = None
    if ctx.incident is not None:
        manifest = f"platform/manifests/boutique/{service}.yaml"
        commits = [
            {"sha": c["sha"][:12], "ts": c["ts"], "files": c.get("files", [])}
            for c in ctx.incident.get("recent_commits", [])
            if manifest in c.get("files", []) and since <= (_parse(c["ts"]) or since) <= said
        ]
        reads.evidence_ids.append(
            ctx.log(
                "incident_commits",
                {"service": service},
                True,
                f"{len(commits)} commits",
                latency_ms=0.0,
            )
        )
        obs["commits"] = commits
    else:
        errors.append("no incident.json (recent commits unknown)")
    drift = None
    try:
        short = _short_name(service)
        objects = [
            *(d for d in reads.kube("deployments") if d["metadata"]["name"] == service),
            *(c for c in reads.kube("configmaps") if short in c["metadata"]["name"]),
        ]
        drift = []
        for obj in objects:
            for entry in obj["metadata"].get("managedFields", []):
                moment = _parse(entry.get("time"))
                if entry.get("manager") in SYNC_MANAGERS or moment is None:
                    continue
                if since <= moment <= said:
                    drift.append(
                        {
                            "object": obj["metadata"]["name"],
                            "manager": entry["manager"],
                            "time": entry["time"],
                        }
                    )
        obs["drift"] = drift
    except Exception as exc:  # noqa: BLE001 - one reader failing makes the claim unverifiable
        errors.append(f"kube read failed: {_err(exc)}")
    if commits or drift:
        what = "commit" if commits else f"out-of-band change by {drift[0]['manager']}"
        return _result(
            claim, reads, "confirmed", "commits+drift", obs, f"{what} to {service} in window"
        )
    if commits is not None and drift is not None:
        return _result(
            claim,
            reads,
            "contradicted",
            "commits+drift",
            obs,
            f"no commit and no out-of-band change to {service} since {_iso(since)}",
        )
    return _result(claim, reads, "unverifiable", "commits+drift", obs, "; ".join(errors))


def _owner(obj: dict, kind: str) -> str | None:
    for ref in obj.get("metadata", {}).get("ownerReferences", []):
        if ref.get("kind") == kind:
            return ref.get("name")
    return None


def _check_action(claim: Claim, ctx: CheckContext, reads: _Reads) -> CheckResult:
    service = claim.service
    obs: dict[str, Any] = {"service": service}
    if not _RESTART_VERB.search(claim.quote):
        return _result(
            claim, reads, "unverifiable", "restart", obs, "only restarts/pod deletes are checkable"
        )
    said = _parse(claim.said_at) or ctx.window[1]
    claimed = _parse(claim.time_start)
    start = claimed - ACTION_LEAD if claimed else said - ACTION_DEFAULT_LOOKBACK
    end = said + ACTION_LAG
    obs["window"] = [_iso(start), _iso(end)]
    replicasets = {
        rs["metadata"]["name"]: _parse(rs["metadata"].get("creationTimestamp"))
        for rs in reads.kube("replicasets")
        if _owner(rs, "Deployment") == service
    }
    replacements = []
    for pod in reads.kube("pods"):
        rs = _owner(pod, "ReplicaSet")
        created = _parse(pod["metadata"].get("creationTimestamp"))
        rs_created = replicasets.get(rs) if rs else None
        if created and rs_created and start <= created <= end and created - rs_created > RS_MIN_AGE:
            replacements.append(pod["metadata"]["name"])
    restarted = []
    for dep in reads.kube("deployments"):
        if dep["metadata"]["name"] != service:
            continue
        ann = dep.get("spec", {}).get("template", {}).get("metadata", {}).get("annotations") or {}
        moment = _parse(ann.get("kubectl.kubernetes.io/restartedAt"))
        if moment and start <= moment <= end:
            restarted.append(_iso(moment))
    obs.update(replacement_pods=sorted(replacements), rollout_restarts=restarted)
    if replacements or restarted:
        return _result(
            claim,
            reads,
            "confirmed",
            "restart",
            obs,
            "pod replaced in its ReplicaSet, or rollout restart",
        )
    return _result(
        claim,
        reads,
        "contradicted",
        "restart",
        obs,
        f"no pod of {service} was replaced in the window",
    )


_CHECKS = {
    "symptom": _check_symptom,
    "time": _check_time,
    "scope": _check_scope,
    "suspected_cause": _check_cause,
    "action_taken": _check_action,
}
_NEEDS_SERVICE = {"symptom", "suspected_cause", "action_taken"}


def check_claim(claim: Claim, ctx: CheckContext) -> CheckResult:
    reads = _Reads(ctx)
    if claim.kind in _NEEDS_SERVICE and not claim.service:
        named = f" ({claim.service_text})" if claim.service_text else ""
        return _result(
            claim,
            reads,
            "unverifiable",
            "none",
            {"service_text": claim.service_text},
            f"no service in our telemetry{named}",
        )
    try:
        return _CHECKS[claim.kind](claim, ctx, reads)
    except Exception as exc:  # noqa: BLE001 - a reader error must not sink the whole report
        return _result(claim, reads, "unverifiable", "error", {}, f"reader error: {_err(exc)}")
