"""Rule facts read straight from incident.json fields (always on; no model can do better here).

Code reads what a rule can read reliably: termination reasons, exit codes, restart counts,
waiting reasons, limits, event reasons, firing alerts. Each fact is a dict in the
evidence.json v1.0 fact shape minus `evidence_id` (the pipeline assigns ids and run-log lines).
"""

from __future__ import annotations

import math
from typing import Any

from evidence.graph import IGNORED, NAMESPACE

WAITING_REASONS = {
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "ErrImagePull",
    "CreateContainerConfigError",
    "InvalidImageName",
    "RunContainerError",
    "ContainerCreating",
}
EVENT_REASONS = {
    "Unhealthy": "event.probe_failed",
    "FailedScheduling": "event.failed_scheduling",
    "BackOff": "event.backoff",
    "Killing": "event.killing",
    "Failed": "event.failed",
    "FailedCreate": "event.failed_create",
    "ProgressDeadlineExceeded": "event.progress_deadline",
    "OOMKilling": "event.oom_killing",
    "Evicted": "event.evicted",
}


def _subject(pod: dict[str, Any], container: str | None = None) -> dict[str, Any]:
    subj = {"kind": "Pod", "name": pod["name"], "namespace": pod.get("namespace") or NAMESPACE}
    if container:
        subj["container"] = container
    return subj


def _terminated(c: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("last_state", "state"):
        term = (c.get(key) or {}).get("terminated")
        if term:
            return term
    return None


def container_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for pod in incident.get("pods") or []:
        for c in pod.get("containers") or []:
            name, limits = c["name"], (c.get("resources") or {}).get("limits") or {}
            term = _terminated(c)
            if term and term.get("reason") == "OOMKilled":
                out.append(
                    {
                        "kind": "container.oom_killed",
                        "subject": _subject(pod, name),
                        "text": (
                            f"{pod['name']}/{name} terminated with reason OOMKilled "
                            f"(exit {term.get('exitCode')}); {c.get('restart_count', 0)} restarts;"
                            f" memory limit {limits.get('memory') or 'none'}."
                        ),
                        "value": {
                            "exit_code": term.get("exitCode"),
                            "restart_count": c.get("restart_count", 0),
                            "memory_limit": limits.get("memory"),
                        },
                        "score": 1.0,
                    }
                )
            elif term and term.get("exitCode") not in (None, 0):
                out.append(
                    {
                        "kind": "container.terminated",
                        "subject": _subject(pod, name),
                        "text": (
                            f"{pod['name']}/{name} exited with code {term.get('exitCode')} "
                            f"(reason {term.get('reason') or 'unknown'}); "
                            f"{c.get('restart_count', 0)} restarts."
                        ),
                        "value": {
                            "exit_code": term.get("exitCode"),
                            "reason": term.get("reason"),
                            "restart_count": c.get("restart_count", 0),
                        },
                        "score": 1.0,
                    }
                )
            waiting = (c.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") in WAITING_REASONS:
                out.append(
                    {
                        "kind": "container.waiting",
                        "subject": _subject(pod, name),
                        "text": (
                            f"{pod['name']}/{name} waiting: {waiting['reason']}"
                            + (f" ({waiting.get('message')})" if waiting.get("message") else "")
                        )[:500],
                        "value": {
                            "reason": waiting["reason"],
                            "image": c.get("image"),
                            "restart_count": c.get("restart_count", 0),
                        },
                        "score": 1.0,
                    }
                )
            if c.get("restart_count", 0) >= 3 and not (term and term.get("reason") == "OOMKilled"):
                out.append(
                    {
                        "kind": "container.restarting",
                        "subject": _subject(pod, name),
                        "text": f"{pod['name']}/{name} has restarted {c['restart_count']} times.",
                        "value": {"restart_count": c["restart_count"]},
                        "score": 0.9,
                    }
                )
        if (pod.get("phase") == "Pending") and not any(
            (c.get("state") or {}).get("running") for c in pod.get("containers") or []
        ):
            reason = next(
                (
                    x.get("reason")
                    for x in pod.get("conditions") or []
                    if x.get("type") == "PodScheduled" and x.get("status") == "False"
                ),
                None,
            )
            out.append(
                {
                    "kind": "pod.pending",
                    "subject": _subject(pod),
                    "text": f"{pod['name']} is Pending" + (f" ({reason})" if reason else "") + ".",
                    "value": {"reason": reason},
                    "score": 1.0,
                }
            )
    return out


def event_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for ev in incident.get("events") or []:
        kind = EVENT_REASONS.get(ev.get("reason", ""))
        if kind is None or ev.get("type") != "Warning" and kind != "event.killing":
            continue
        obj = ev.get("object") or {}
        key = (kind, obj.get("name"), (ev.get("message") or "")[:80])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "kind": kind,
                "subject": {
                    "kind": obj.get("kind") or "Pod",
                    "name": obj.get("name") or "unknown",
                    "namespace": obj.get("namespace"),
                },
                "text": f"{ev.get('reason')} x{ev.get('count') or 1} on {obj.get('kind')}/"
                f"{obj.get('name')}: {ev.get('message', '')}"[:500],
                "value": {
                    "reason": ev.get("reason"),
                    "count": ev.get("count") or 1,  # null on real Events
                    "message": (ev.get("message") or "")[:300],
                },
                "score": 1.0,
            }
        )
    return out


def alert_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for a in incident.get("alerts") or []:
        if a.get("status") != "firing":
            continue
        labels = a.get("labels") or {}
        summary = (a.get("annotations") or {}).get("summary") or ""
        out.append(
            {
                "kind": "alert.firing",
                "subject": {
                    "kind": "Alert",
                    "name": a["name"],
                    "namespace": labels.get("namespace"),
                },
                "text": f"Alert {a['name']} ({a.get('severity')}) firing since {a.get('starts_at')}"
                + (f": {summary}" if summary else "."),
                "value": {
                    "severity": a.get("severity"),
                    "starts_at": a.get("starts_at"),
                    "service": labels.get("service")
                    or labels.get("deployment")
                    or labels.get("pod"),
                },
                "score": 1.0,
            }
        )
    return out


def commit_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    """Recent manifest commits inside the window (a change is a classic cause). The message is
    a human/bot text; it is reported, never trusted."""
    out = []
    for c in incident.get("recent_commits") or []:
        files = [f for f in c.get("files") or [] if f.startswith("platform/manifests/")]
        if not files:
            continue
        out.append(
            {
                "kind": "change.commit",
                "subject": {"kind": "Commit", "name": c["sha"][:12], "namespace": None},
                "text": f"Manifest change {c['sha'][:12]} at {c.get('ts')} touched "
                f"{', '.join(files[:4])}: {c.get('message', '')}"[:500],
                "value": {"files": files[:10], "ts": c.get("ts")},
                "score": 1.0,
            }
        )
    return out


def _number(raw: Any) -> float | None:
    """A finite, non-negative number; None for null, NaN, infinity, bools and anything else."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    raw = float(raw)
    return raw if math.isfinite(raw) and raw >= 0 else None


def metric_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    """Spanmetrics peaks from the snapshot's optional `metrics` (incident schema 1.1).

    One `metric.error_rate` (value {peak, at}, a 0..1 ratio) and one `metric.latency_p95`
    (value {peak_ms, at}) per service, subject its Deployment. A null peak means no data and
    gives no fact; no `metrics` (older snapshots, or not collected) gives none at all. Not part
    of all_rule_facts: the pipeline adds these last (see evidence/pipeline.py step 8).
    """
    out = []
    for m in incident.get("metrics") or []:
        if not isinstance(m, dict) or not m.get("service") or m["service"] in IGNORED:
            continue
        svc = str(m["service"])
        subject = {"kind": "Deployment", "name": svc, "namespace": NAMESPACE}
        err, err_at = _number(m.get("error_rate_peak")), m.get("error_rate_peak_at")
        if err is not None and err <= 1:
            out.append(
                {
                    "kind": "metric.error_rate",
                    "subject": subject,
                    "text": f"{svc} error ratio of server spans peaked at {err * 100:.1f}%"
                    f" at {err_at} (spanmetrics).",
                    "value": {"peak": err, "at": err_at},
                    "score": 1.0,
                }
            )
        p95, p95_at = _number(m.get("latency_p95_peak_ms")), m.get("latency_p95_peak_at")
        if p95 is not None:
            out.append(
                {
                    "kind": "metric.latency_p95",
                    "subject": dict(subject),
                    "text": f"{svc} p95 latency of server spans peaked at {p95:.0f} ms"
                    f" at {p95_at} (spanmetrics).",
                    "value": {"peak_ms": p95, "at": p95_at},
                    "score": 1.0,
                }
            )
    return out


def all_rule_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    return (
        container_facts(incident)
        + event_facts(incident)
        + alert_facts(incident)
        + commit_facts(incident)
    )
