"""Pure extraction of Tier 0 facts from incident.json and evidence.json.

Nothing here touches the cluster, Git or a model. Routing rules (the playbooks' `match`
lines) are evaluated against the flat fact dicts built here, so every fact name a playbook
uses must be produced by `candidates()`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

NAMESPACE = "boutique"

# Alert names from platform/manifests/monitoring/rules.yaml. Workload alerts point at the
# broken workload; trace alerts (spanmetrics) fire on callers too, so they're symptoms.
WORKLOAD_ALERTS = frozenset(
    {
        "PodCrashLooping",
        "ContainerOOMKilled",
        "PodNotReady",
        "DeploymentRolloutStuck",
        "ImagePullFailing",
        "ServiceNoEndpoints",
    }
)
TRACE_ALERTS = frozenset({"HighErrorRate", "HighLatencyP95", "DependencyErrorRate"})

# Who calls whom in Online Boutique v0.10.7 (the *_ADDR env vars each service maps, e.g.
# https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.7/src/frontend/main.go#L132-L137
# and src/checkoutservice/main.go#L111-L116).
CALLS: dict[str, frozenset[str]] = {
    "loadgenerator": frozenset({"frontend"}),
    "frontend": frozenset(
        {
            "adservice",
            "cartservice",
            "checkoutservice",
            "currencyservice",
            "productcatalogservice",
            "recommendationservice",
            "shippingservice",
        }
    ),
    "checkoutservice": frozenset(
        {
            "cartservice",
            "currencyservice",
            "emailservice",
            "paymentservice",
            "productcatalogservice",
            "shippingservice",
        }
    ),
    "recommendationservice": frozenset({"productcatalogservice"}),
    "cartservice": frozenset({"redis-cart"}),
}

# Go services: panic(fmt.Sprintf("environment variable %q not set", envKey))
#   https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.7/src/checkoutservice/main.go#L202-L208
# recommendationservice raises 'PRODUCT_CATALOG_SERVICE_ADDR environment variable not set'
#   https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.7/src/recommendationservice/recommendation_server.py#L131-L133
_ENV_PATTERNS = (
    re.compile(r'environment variable "([A-Z][A-Z0-9_]*)" not set'),
    re.compile(r"\b([A-Z][A-Z0-9_]*) environment variable not set"),
)
_RS_HASH = re.compile(r"^(?P<deploy>.+)-[a-z0-9]{5,10}$")


@dataclass(frozen=True)
class Candidate:
    """One possible Tier 0 target and the facts the playbook rules are evaluated on."""

    target: dict[str, str]
    facts: dict[str, Any]
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)


def workload_of(pod: dict[str, Any]) -> str | None:
    """Deployment name of a boutique pod; None for other namespaces or non-Deployment owners."""
    if pod.get("namespace") != NAMESPACE:
        return None
    owner = pod.get("owner") or {}
    if owner.get("kind") == "Deployment":
        return owner.get("name") or None
    if owner.get("kind") == "ReplicaSet":
        m = _RS_HASH.match(owner.get("name", ""))
        return m["deploy"] if m else None
    return None


def missing_env_var(text: str) -> str:
    for pattern in _ENV_PATTERNS:
        m = pattern.search(text or "")
        if m:
            return m.group(1)
    return ""


def callers_of(service: str) -> frozenset[str]:
    """Every service that reaches `service` directly or transitively."""
    found: set[str] = set()
    frontier = {service}
    while frontier:
        nxt = {src for src, dsts in CALLS.items() if dsts & frontier} - found
        found |= nxt
        frontier = nxt
    return frozenset(found)


def alerting_services(incident: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(services with firing workload alerts, services with firing trace alerts) in boutique."""
    workload, trace = set(), set()
    for a in incident.get("alerts", []):
        labels = a.get("labels", {})
        svc = labels.get("service")
        if (
            a.get("status") != "firing"
            or not svc
            or labels.get("namespace", NAMESPACE) != NAMESPACE
        ):
            continue
        if a.get("name") in WORKLOAD_ALERTS:
            workload.add(svc)
        elif a.get("name") in TRACE_ALERTS:
            trace.add(svc)
    return workload, trace


def class_score(evidence: dict[str, Any], target: dict[str, str]) -> tuple[str, float, str] | None:
    """The SIE `class.fault_cause` (label, score, evidence_id) for the target, if any."""
    return _scored_fact(evidence, target, "class.fault_cause")


def decide_score(evidence: dict[str, Any], target: dict[str, str]) -> tuple[str, float, str] | None:
    return _scored_fact(evidence, target, "class.decide")


def _scored_fact(evidence: dict[str, Any], target: dict[str, str], kind: str):
    best = None
    for f in evidence.get("facts", []):
        subj = f.get("subject") or {}
        if f.get("kind") != kind or subj.get("name") != target.get("name"):
            continue
        if subj.get("kind") not in (None, target.get("kind")):
            continue
        if subj.get("namespace", NAMESPACE) != target.get("namespace", NAMESPACE):
            continue
        label = (f.get("value") or {}).get("label")
        score = f.get("score")
        if not isinstance(label, str) or isinstance(score, bool):
            continue
        if not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
            continue  # NaN would slip past `score < threshold`; out-of-range is not a probability
        if not f.get("evidence_id"):
            continue  # a decision may only cite facts that carry an id
        if best is None or score > best[1]:
            best = (label, float(score), f["evidence_id"])
    return best


def _ready(pod: dict[str, Any]) -> bool:
    return any(
        c.get("type") == "Ready" and c.get("status") == "True" for c in pod.get("conditions", [])
    )


def _pod_facts_by_name(evidence: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for f in evidence.get("facts", []):
        subj = f.get("subject") or {}
        if subj.get("kind") == "Pod" and subj.get("namespace", NAMESPACE) == NAMESPACE:
            out.setdefault(subj.get("name", ""), []).append(f)
    return out


# kubelet pull-failure text for a tag/digest that doesn't exist, as opposed to a registry
# outage (timeout, 5xx, 429, DNS), which must never trigger an image revert.
_IMAGE_MISSING = re.compile(r"not found|manifest unknown", re.IGNORECASE)
_LIVENESS = re.compile(r"^Liveness probe failed")


def pod_events(incident: dict[str, Any], pod_names: set[str]) -> list[dict[str, Any]]:
    """Warning events on these boutique Pods, last seen inside the incident window."""
    start = (incident.get("window") or {}).get("start", "")
    return [
        e
        for e in incident.get("events", [])
        if e.get("type") == "Warning"
        and (e.get("object") or {}).get("kind") == "Pod"
        and (e.get("object") or {}).get("namespace") == NAMESPACE
        and (e.get("object") or {}).get("name") in pod_names
        and str(e.get("ts", "")) >= start  # ISO-8601 UTC strings compare in time order
    ]


def _events_matching(
    incident: dict[str, Any], pod_names: set[str], reason: str, pattern: re.Pattern[str]
) -> int:
    return sum(
        e.get("count", 1)
        for e in pod_events(incident, pod_names)
        if e.get("reason") == reason and pattern.search(e.get("message") or "")
    )


def _probe_failures(incident: dict[str, Any], pod_names: set[str]) -> int:
    return sum(
        e.get("count", 1) for e in pod_events(incident, pod_names) if e.get("reason") == "Unhealthy"
    )


PROBE_KINDS = {
    "Liveness": "livenessProbe",
    "Readiness": "readinessProbe",
    "Startup": "startupProbe",
}
_PROBE_MSG = re.compile(r"^(Liveness|Readiness|Startup) probe failed")


def failing_probes(incident: dict[str, Any], pod_names: set[str]) -> set[str]:
    """Which probe fields (livenessProbe, ...) the events say are failing."""
    out = set()
    for e in pod_events(incident, pod_names):
        m = _PROBE_MSG.match(e.get("message") or "") if e.get("reason") == "Unhealthy" else None
        if m:
            out.add(PROBE_KINDS[m.group(1)])
    return out


def _container_facts(c: dict[str, Any]) -> dict[str, Any]:
    term = (c.get("last_state") or {}).get("terminated") or {}
    waiting = (c.get("state") or {}).get("waiting") or {}
    return {
        "container.lastState.terminated.reason": term.get("reason") or "",
        "container.lastState.terminated.exitCode": int(term.get("exitCode", -1)),
        "container.state.waiting.reason": waiting.get("reason") or "",
        "container.restart_count": int(c.get("restart_count", 0)),
        "container.ready": bool(c.get("ready")),
        "container.memory_limit": (c.get("resources") or {}).get("limits", {}).get("memory", ""),
        "container.image": c.get("image", ""),
    }


def _workload_containers(incident: dict[str, Any], evidence: dict[str, Any]) -> list[Candidate]:
    pods_by_workload: dict[str, list[dict[str, Any]]] = {}
    for p in incident.get("pods", []):
        w = workload_of(p)
        if w:
            pods_by_workload.setdefault(w, []).append(p)
    pod_facts = _pod_facts_by_name(evidence)
    out = []
    for workload, pods in sorted(pods_by_workload.items()):
        names = {p["name"] for p in pods}
        shared = {
            "workload.pods_seen": len(pods),
            "workload.pods_not_ready": sum(not _ready(p) for p in pods),
            "events.probe_failed": _probe_failures(incident, names),
            "events.liveness_failed": _events_matching(incident, names, "Unhealthy", _LIVENESS),
            "events.image_not_found": _events_matching(incident, names, "Failed", _IMAGE_MISSING),
        }
        container_names = sorted({c["name"] for p in pods for c in p.get("containers", [])})
        for cname in container_names:
            pairs = [(p, c) for p in pods for c in p.get("containers", []) if c["name"] == cname]
            # The worst pod (most restarts, then not ready) speaks for the workload.
            worst_pod, worst = max(
                pairs, key=lambda pc: (pc[1].get("restart_count", 0), not pc[1].get("ready", True))
            )
            refs, env_var, oom = [], "", False
            for p, _ in pairs:
                for f in pod_facts.get(p["name"], []):
                    if f.get("subject", {}).get("container", cname) != cname:
                        continue
                    kind = f.get("kind", "")
                    if kind == "container.oom_killed":
                        oom = True
                        refs.append(f["evidence_id"])
                    elif kind.startswith("log.") and not env_var:
                        env_var = missing_env_var(f.get("text", ""))
                        if env_var:
                            refs.append(f["evidence_id"])
            # A crash loop is only a probe's doing if the liveness probe is what kills it.
            waiting = ((worst.get("state") or {}).get("waiting") or {}).get("reason")
            explains = waiting != "CrashLoopBackOff" or shared["events.liveness_failed"] >= 1
            facts = {
                **_container_facts(worst),
                **shared,
                "probe.explains_state": explains,
                "evidence.oom_killed": oom,
                "log.missing_env_var": env_var,
            }
            target = {
                "kind": "Deployment",
                "name": workload,
                "namespace": NAMESPACE,
                "container": cname,
            }
            out.append(Candidate(target=target, facts=facts, evidence_refs=tuple(refs)))
    return out


def _service_candidates(incident: dict[str, Any]) -> list[Candidate]:
    services = sorted(
        {
            a["labels"]["service"]
            for a in incident.get("alerts", [])
            if a.get("name") == "ServiceNoEndpoints"
            and a.get("status") == "firing"
            and a.get("labels", {}).get("service")
            and a["labels"].get("namespace", NAMESPACE) == NAMESPACE
        }
    )
    out = []
    for svc in services:
        # Online Boutique names each Service after the Deployment that backs it.
        pods = [p for p in incident.get("pods", []) if workload_of(p) == svc]
        bad = [
            c
            for p in pods
            for c in p.get("containers", [])
            if (c.get("state") or {}).get("waiting")
        ]
        facts = {
            "service.no_endpoints": True,
            "workload.pods_seen": len(pods),
            "workload.pods_not_ready": sum(not _ready(p) for p in pods),
            "workload.containers_waiting": len(bad),
        }
        out.append(
            Candidate(target={"kind": "Service", "name": svc, "namespace": NAMESPACE}, facts=facts)
        )
    return out


def candidates(incident: dict[str, Any], evidence: dict[str, Any]) -> list[Candidate]:
    """Every (Deployment, container) seen in the incident's pods, then every Service with a
    ServiceNoEndpoints alert, each with its flat fact dict."""
    return _workload_containers(incident, evidence) + _service_candidates(incident)


# Fact names `candidates()` produces, per target kind. Playbook rules are checked against
# these at load time, so a rule can't name a fact that doesn't exist.
FACT_NAMES: dict[str, frozenset[str]] = {
    "Deployment": frozenset(
        {
            "container.lastState.terminated.reason",
            "container.lastState.terminated.exitCode",
            "container.state.waiting.reason",
            "container.restart_count",
            "container.ready",
            "container.memory_limit",
            "container.image",
            "workload.pods_seen",
            "workload.pods_not_ready",
            "events.probe_failed",
            "events.liveness_failed",
            "events.image_not_found",
            "probe.explains_state",
            "evidence.oom_killed",
            "log.missing_env_var",
        }
    ),
    "Service": frozenset(
        {
            "service.no_endpoints",
            "workload.pods_seen",
            "workload.pods_not_ready",
            "workload.containers_waiting",
        }
    ),
}
