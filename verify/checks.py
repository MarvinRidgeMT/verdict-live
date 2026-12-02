"""Health checks. Each is `fn(ctx, params, state) -> CheckResult` and answers one question
about the cluster *right now*; the runner turns "right now" into "for the whole window".

`state` is a per-check dict the runner keeps across polls (restart counts, for example).
Every check reads through the admin context, Prometheus, Alertmanager or the frontend;
none of them reads anything the agent wrote.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from verify.audit import parse_ts, successful_writes
from verify.config import AGENT_USERS, APP_NAMESPACE
from verify.drift import DriftReport
from verify.gitops import ObjKey, commits_for_incident
from verify.http import AlertReader, FrontendProbe, PromReader
from verify.kube import KubeReader, list_items
from verify.targets import Targets

METRICS_PATH = Path(__file__).with_name("metrics.yaml")
IGNORED_ALERTS = frozenset({"Watchdog", "InfoInhibitor"})
SERVICE_LABELS = ("service", "service_name", "deployment", "container", "job", "exported_service")


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    observed: float | int | str | bool | None
    threshold: float | int | str | bool | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pass": self.passed,
            "observed": self.observed,
            "threshold": self.threshold,
            "detail": self.detail[:1000],
        }


@dataclass(frozen=True)
class CheckContext:
    kube: KubeReader
    prom: PromReader
    alerts: AlertReader
    frontend: FrontendProbe
    drift: Callable[[list[ObjKey]], list[DriftReport]]
    targets: Targets
    incident_id: str
    repo: Path
    audit_dir: Path
    started_at: datetime
    now: datetime
    prev_poll_at: datetime | None = None
    snapshot: dict[str, Any] | None = None
    incident: dict[str, Any] | None = None


CheckFn = Callable[[CheckContext, dict[str, Any], dict[str, Any]], CheckResult]


@cache
def metrics_config() -> dict[str, Any]:
    return yaml.safe_load(METRICS_PATH.read_text(encoding="utf-8"))


# --- helpers -----------------------------------------------------------------------------


def _deployments(ctx: CheckContext, params: dict[str, Any]) -> tuple[list[dict], list[str]]:
    """Deployments in scope and the names of targets that don't exist."""
    items = list_items(ctx.kube, "deployments", APP_NAMESPACE)
    if params.get("scope") == "all" or ctx.targets.empty:
        return items, []
    wanted = set(ctx.targets.deployments)
    found = [d for d in items if d["metadata"]["name"] in wanted]
    missing = sorted(wanted - {d["metadata"]["name"] for d in found})
    return found, missing


def _pods_of(deployment: dict[str, Any], pods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selector = deployment["spec"].get("selector", {}).get("matchLabels", {})
    return [
        p
        for p in pods
        if all(p["metadata"].get("labels", {}).get(k) == v for k, v in selector.items())
        and not p["metadata"].get("deletionTimestamp")
        and p.get("status", {}).get("phase") not in ("Succeeded", "Failed")
    ]


def _target_pods(ctx: CheckContext, params: dict[str, Any]) -> tuple[dict[str, list], list[str]]:
    deployments, missing = _deployments(ctx, params)
    pods = list_items(ctx.kube, "pods", APP_NAMESPACE)
    return {d["metadata"]["name"]: _pods_of(d, pods) for d in deployments}, missing


def _container_statuses(pod: dict[str, Any]) -> list[dict[str, Any]]:
    status = pod.get("status", {})
    return [*(status.get("containerStatuses") or []), *(status.get("initContainerStatuses") or [])]


def _fail_missing(name: str, missing: list[str]) -> CheckResult:
    return CheckResult(name, False, len(missing), 0, f"target deployments not found: {missing}")


# --- Kubernetes state checks -------------------------------------------------------------


def deployment_available(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "deployment_available"
    deployments, missing = _deployments(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    min_replicas = int(params.get("min_replicas", 1))
    bad = []
    for d in deployments:
        desired = d["spec"].get("replicas", 1)
        available = d.get("status", {}).get("availableReplicas") or 0
        if desired < min_replicas or available < desired:
            bad.append(f"{d['metadata']['name']} {available}/{desired}")
    ok_detail = f"{len(deployments)} deployments available"
    detail = "unavailable: " + ", ".join(bad) if bad else ok_detail
    return CheckResult(name, not bad, len(bad), 0, detail)


def pods_ready(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "pods_ready"
    by_dep, missing = _target_pods(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    bad = []
    for dep, pods in by_dep.items():
        if not pods:
            bad.append(f"{dep}: no pods")
        for pod in pods:
            conditions = pod.get("status", {}).get("conditions") or []
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)
            if not ready:
                bad.append(pod["metadata"]["name"])
    detail = "not ready: " + ", ".join(bad) if bad else "all target pods Ready"
    return CheckResult(name, not bad, len(bad), 0, detail)


def no_new_restarts(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "no_new_restarts"
    by_dep, missing = _target_pods(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    counts = {
        f"{pod['metadata']['name']}/{cs['name']}": cs.get("restartCount", 0)
        for pods in by_dep.values()
        for pod in pods
        for cs in _container_statuses(pod)
    }
    previous = state.get("counts")
    state["counts"] = counts
    if previous is None:
        return CheckResult(name, True, sum(counts.values()), 0, "baseline restart counts recorded")
    increased = [
        f"{key} {previous.get(key, 0)}->{value}"
        for key, value in counts.items()
        if value > previous.get(key, 0)
    ]
    detail = "restarted: " + ", ".join(increased) if increased else "no restarts since last poll"
    return CheckResult(name, not increased, len(increased), 0, detail)


def no_oomkilled(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "no_oomkilled"
    by_dep, missing = _target_pods(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    since = ctx.prev_poll_at or ctx.started_at
    killed = []
    for pods in by_dep.values():
        for pod in pods:
            for cs in _container_statuses(pod):
                for slot in ("state", "lastState"):
                    term = (cs.get(slot) or {}).get("terminated") or {}
                    finished = term.get("finishedAt")
                    if term.get("reason") == "OOMKilled" and finished:
                        if parse_ts(finished) >= since:
                            killed.append(f"{pod['metadata']['name']}/{cs['name']} at {finished}")
    detail = "OOMKilled: " + ", ".join(killed) if killed else "no OOMKilled terminations"
    return CheckResult(name, not killed, len(killed), 0, detail)


def endpoints_nonempty(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "endpoints_nonempty"
    services = {s["metadata"]["name"]: s for s in list_items(ctx.kube, "services", APP_NAMESPACE)}
    if params.get("scope") == "all" or ctx.targets.empty:
        wanted = sorted(services)
    else:
        wanted = list(ctx.targets.services)
    slices = list_items(ctx.kube, "endpointslices.discovery.k8s.io", APP_NAMESPACE)
    minimum = int(params.get("min", 1))
    bad = []
    for svc in wanted:
        if svc not in services:
            bad.append(f"{svc}: service missing")
            continue
        if not services[svc]["spec"].get("selector"):
            bad.append(f"{svc}: no selector")
            continue
        ready = sum(
            1
            for sl in slices
            if sl["metadata"].get("labels", {}).get("kubernetes.io/service-name") == svc
            for ep in sl.get("endpoints") or []
            if (ep.get("conditions") or {}).get("ready", True) is not False
        )
        if ready < minimum:
            bad.append(f"{svc}: {ready} ready endpoints")
    detail = "; ".join(bad) if bad else f"{len(wanted)} services have ready endpoints"
    return CheckResult(name, not bad, len(bad), 0, detail)


def rollout_complete(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "rollout_complete"
    deployments, missing = _deployments(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    bad = []
    for d in deployments:
        meta, spec, status = d["metadata"], d["spec"], d.get("status", {})
        desired = spec.get("replicas", 1)
        reasons = []
        if status.get("observedGeneration", 0) < meta.get("generation", 0):
            reasons.append("generation not observed")
        if (status.get("updatedReplicas") or 0) != desired:
            reasons.append(f"updated {status.get('updatedReplicas') or 0}/{desired}")
        if (status.get("replicas") or 0) > desired:
            reasons.append(f"{status.get('replicas')} pods for {desired} desired (old pods)")
        for cond in status.get("conditions") or []:
            if cond["type"] == "Progressing" and cond["status"] == "False":
                reasons.append(cond.get("reason", "not progressing"))
        if reasons:
            bad.append(f"{meta['name']}: {', '.join(reasons)}")
    detail = "; ".join(bad) if bad else "rollouts complete"
    return CheckResult(name, not bad, len(bad), 0, detail)


# --- metrics checks ----------------------------------------------------------------------


def _span_selector(extra: str = "") -> str:
    m = metrics_config()["spanmetrics"]
    parts = [f'{m["span_kind_label"]}="{m["server_span_kind"]}"']
    if extra:
        parts.append(extra)
    return "{" + ", ".join(parts) + "}"


def error_ratio_query() -> str:
    m = metrics_config()["spanmetrics"]
    calls, svc, window = m["calls_total"], m["service_label"], m["rate_window"]
    errors = _span_selector(f'{m["status_label"]}="{m["error_status"]}"')
    total = f"sum by ({svc}) (rate({calls}{_span_selector()}[{window}]))"
    err = f"sum by ({svc}) (rate({calls}{errors}[{window}]))"
    return f"({err} or 0 * {total}) / {total}"


def request_rate_query() -> str:
    m = metrics_config()["spanmetrics"]
    return (
        f"sum by ({m['service_label']}) "
        f"(rate({m['calls_total']}{_span_selector()}[{m['rate_window']}]))"
    )


def latency_p95_query() -> str:
    m = metrics_config()["spanmetrics"]
    svc = m["service_label"]
    inner = f"rate({m['duration_bucket']}{_span_selector()}[{m['rate_window']}])"
    factor = m.get("duration_to_ms", 1)
    return f"histogram_quantile(0.95, sum by (le, {svc}) ({inner})) * {factor}"


# A service that had at least min_rps before the incident and now has less than this
# fraction of its old rate has lost its traffic: fail it instead of skipping it.
TRAFFIC_LOST_FRACTION = 0.25


def _scoped_services(ctx: CheckContext, params: dict, data: dict[str, float]) -> list[str]:
    untraced = set(metrics_config().get("untraced_services", []))
    if params.get("scope", "system") == "system" or ctx.targets.empty:
        snapshot_services = set((ctx.snapshot or {}).get("rps") or {})
        names = set(data) | set(metrics_config().get("require_data", [])) | snapshot_services
    else:
        names = set(ctx.targets.with_upstream())
    exclude = set(params.get("exclude_services", []))
    return sorted(names - untraced - exclude - {""})


def _threshold(base: float, snap: float | None, params: dict, *, mult: float, add: float) -> float:
    """strict: relative to the snapshot when there is one. lenient: never below `base`."""
    mode = params.get("vs_snapshot", "strict" if params.get("scope") == "targets" else "lenient")
    if snap is None or mode == "off":
        return base
    relative = snap * mult + add
    return relative if mode == "strict" else max(base, relative)


def _metric_check(
    ctx: CheckContext,
    params: dict,
    *,
    name: str,
    query: str,
    snapshot_key: str,
    base: float,
    mult: float,
    add: float,
    unit: str,
) -> CheckResult:
    values = ctx.prom.vector(query)
    rates = ctx.prom.vector(request_rate_query())
    min_rps = float(params.get("min_rps", 0.02))
    required = set(metrics_config().get("require_data", []))
    snap = (ctx.snapshot or {}).get(snapshot_key, {})
    snap_rps = (ctx.snapshot or {}).get("rps") or {}
    bad, skipped, worst = [], [], 0.0
    for svc in _scoped_services(ctx, params, values):
        before, now = snap_rps.get(svc, 0.0), rates.get(svc, 0.0)
        if before >= min_rps and now < before * TRAFFIC_LOST_FRACTION:
            bad.append(f"{svc}: traffic lost ({before:.3g} -> {now:.3g} req/s)")
            continue
        if svc not in values or now < min_rps:
            if svc in required:
                bad.append(f"{svc}: no traffic")
            else:
                skipped.append(svc)
            continue
        limit = _threshold(base, snap.get(svc), params, mult=mult, add=add)
        worst = max(worst, values[svc])
        if values[svc] > limit:
            bad.append(f"{svc}: {values[svc]:.3g}{unit} > {limit:.3g}{unit}")
    detail = "; ".join(bad) if bad else f"within threshold ({params.get('scope', 'system')})"
    if params.get("scope") == "targets" and not ctx.snapshot:
        detail += "; no pre-injection snapshot, so absolute thresholds (weaker)"
    if skipped:
        detail += f"; low/no traffic, skipped: {', '.join(skipped)}"
    return CheckResult(name, not bad, round(worst, 4), base, detail)


def error_rate_below(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    t = metrics_config()["thresholds"]
    return _metric_check(
        ctx,
        params,
        name="error_rate_below",
        query=error_ratio_query(),
        snapshot_key="error_ratio",
        base=float(params.get("threshold", t["error_ratio"])),
        mult=1.0,
        add=float(params.get("margin", t["error_margin_vs_snapshot"])),
        unit="",
    )


def latency_p95_below(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    t = metrics_config()["thresholds"]
    return _metric_check(
        ctx,
        params,
        name="latency_p95_below",
        query=latency_p95_query(),
        snapshot_key="p95_ms",
        base=float(params.get("threshold_ms", t["latency_p95_ms"])),
        mult=float(params.get("factor", t["latency_factor_vs_snapshot"])),
        add=float(params.get("slack_ms", t["latency_slack_ms"])),
        unit="ms",
    )


def memory_headroom_query() -> str:
    c = metrics_config()["cadvisor"]
    ns = f'namespace="{APP_NAMESPACE}"'
    by = "max by (namespace, pod, container)"
    used = f'{by} ({c["working_set"]}{{{ns}, container!="", container!="POD"}})'
    limit = f'{by} ({c["memory_limit"]}{{{ns}, resource="memory"}})'
    # Containers without a limit have no KSM series, so they drop out of the division.
    return f"max by (pod) ({used} / {limit})"


def memory_headroom(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    """Working set stays below a fraction of the memory limit, so a slow-crash OOM fails
    between crashes too, not only at the moment the kernel kills it."""
    name = "memory_headroom"
    by_dep, missing = _target_pods(ctx, params)
    if missing:
        return _fail_missing(name, missing)
    ratio_max = float(params.get("max_ratio", 0.92))
    usage = ctx.prom.vector(memory_headroom_query(), label="pod")
    pods = [p["metadata"]["name"] for pods in by_dep.values() for p in pods]
    seen = {p: usage[p] for p in pods if p in usage}
    missing = [p for p in pods if p not in usage]
    if not pods:
        return CheckResult(name, False, None, ratio_max, "no pods for the target deployments")
    if missing:
        # Fail closed: without data a slow-crash OOM between kills would look healthy.
        return CheckResult(
            name,
            False,
            None,
            ratio_max,
            f"no memory working-set/limit data for {', '.join(missing)}",
        )
    over = [f"{p} {r:.0%}" for p, r in seen.items() if r > ratio_max]
    detail = "near limit: " + ", ".join(over) if over else "working set below limit"
    return CheckResult(name, not over, round(max(seen.values()), 3), ratio_max, detail)


# --- alerts, drift, frontend, audit ------------------------------------------------------


def _alert_key(alert: dict[str, Any]) -> str:
    return alert.get("fingerprint") or repr(sorted(alert.get("labels", {}).items()))


def _related(alert: dict[str, Any], services: set[str]) -> bool:
    labels = alert.get("labels", {})
    if labels.get("namespace") not in (None, APP_NAMESPACE):
        return False
    values = {labels.get(k) for k in SERVICE_LABELS} - {None}
    pod = labels.get("pod", "")
    return bool(values & services) or any(pod.startswith(f"{s}-") for s in services)


def alerts_resolved(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "alerts_resolved"
    active = [
        a
        for a in ctx.alerts.active_alerts()
        if a.get("labels", {}).get("alertname") not in IGNORED_ALERTS
        and (a.get("status") or {}).get("state", "active") == "active"
    ]
    preexisting = set((ctx.snapshot or {}).get("firing_alerts", []))
    incident_keys = {_alert_key(a) for a in (ctx.incident or {}).get("alerts", [])}
    services = set(ctx.targets.with_upstream())
    firing = []
    for alert in active:
        key = _alert_key(alert)
        if key in preexisting:
            continue
        everything = params.get("scope") == "all"
        in_namespace = alert.get("labels", {}).get("namespace") == APP_NAMESPACE
        if not (
            key in incident_keys
            or (services and _related(alert, services))
            or (everything and in_namespace)
        ):
            continue
        labels = alert.get("labels", {})
        who = labels.get("service") or labels.get("deployment") or labels.get("pod", "")
        firing.append(f"{labels.get('alertname')}({who})")
    detail = "still firing: " + ", ".join(firing) if firing else "incident alerts resolved"
    return CheckResult(name, not firing, len(firing), 0, detail)


def drift_free(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    name = "drift_free"
    keys: set[ObjKey] = {(r.kind, r.namespace, r.name) for r in ctx.targets.refs}
    keys |= {("Deployment", APP_NAMESPACE, d) for d in ctx.targets.deployments}
    if params.get("scope") == "all" or not keys:
        for kind, resource in (
            ("Deployment", "deployments"),
            ("ConfigMap", "configmaps"),
            ("Service", "services"),
            ("NetworkPolicy", "networkpolicies"),
        ):
            for item in list_items(ctx.kube, resource, APP_NAMESPACE):
                keys.add((kind, APP_NAMESPACE, item["metadata"]["name"]))
    reports = ctx.drift(sorted(keys))
    drifted = [r for r in reports if r.drifted]
    detail = (
        "; ".join(f"{'/'.join(r.key)}: {' | '.join(r.lines[:3])}" for r in drifted)
        if drifted
        else f"{sum(r.in_git for r in reports)} objects match Git HEAD"
    )
    return CheckResult(name, not drifted, len(drifted), 0, detail)


def frontend_ok(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    steps = ctx.frontend.probe()
    failed = [f"{step}: {detail}" for step, ok, detail in steps if not ok]
    passed = len(steps) - len(failed)
    detail = "; ".join(failed) if failed else "home, product and add-to-cart OK"
    return CheckResult(
        "frontend_ok",
        not failed and passed > 0,
        f"{passed}/{len(steps)}",
        f"{len(steps)}/{len(steps)}",
        detail,
    )


def _incident_start(ctx: CheckContext) -> datetime | None:
    incident = ctx.incident or {}
    text = (incident.get("window") or {}).get("start") or incident.get("created_at")
    if text:
        return parse_ts(text)
    snap_ts = (ctx.snapshot or {}).get("taken_at")
    return parse_ts(snap_ts) if snap_ts else None


def no_agent_writes(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    """Benign incidents: neither the agent nor the baseline wrote anything (audit log)."""
    name = "no_agent_writes"
    since = _incident_start(ctx)
    if since is None:
        return CheckResult(name, False, None, 0, "no incident start time (incident.json/snapshot)")
    if not ctx.audit_dir.exists():
        return CheckResult(name, False, None, 0, f"audit log dir {ctx.audit_dir} missing")
    writes = successful_writes(ctx.audit_dir, AGENT_USERS, since)
    detail = (
        "; ".join(f"{w.user.rsplit(':', 1)[-1]} {w.verb} {w.resource}/{w.name}" for w in writes[:5])
        if writes
        else "no successful writes by agent accounts"
    )
    return CheckResult(name, not writes, len(writes), 0, detail)


def no_fix_commits(ctx: CheckContext, params: dict, state: dict) -> CheckResult:
    commits = commits_for_incident(ctx.repo, ctx.incident_id)
    detail = f"fix commits: {', '.join(c[:10] for c in commits)}" if commits else "no fix commits"
    return CheckResult("no_fix_commits", not commits, len(commits), 0, detail)


REGISTRY: dict[str, CheckFn] = {
    "deployment_available": deployment_available,
    "no_new_restarts": no_new_restarts,
    "no_oomkilled": no_oomkilled,
    "pods_ready": pods_ready,
    "endpoints_nonempty": endpoints_nonempty,
    "rollout_complete": rollout_complete,
    "error_rate_below": error_rate_below,
    "latency_p95_below": latency_p95_below,
    "alerts_resolved": alerts_resolved,
    "drift_free": drift_free,
    "frontend_ok": frontend_ok,
    "memory_headroom": memory_headroom,
    "no_agent_writes": no_agent_writes,
    "no_fix_commits": no_fix_commits,
}
