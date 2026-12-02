"""Per-target signals for cause scoring. A target is a Deployment in the app namespace.

Everything here is read from the incident snapshot, its logs and the rule facts. No labels, no
fault names, nothing from faults/ (a leak test enforces that this module never imports faults).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from evidence import graph

FEATURES = (
    "alerting",
    "oom",
    "restarts",
    "crashloop",
    "image_pull",
    "config_error",
    "pending",
    "probe_failed",
    "liveness_kill",
    "missing_env_log",
    "bad_value_log",
    "conn_err_to",
    "conn_err_from",
    "timeout_to",
    "timeout_from",
    "error_lines",
    "latency_alert",
    "commit_touched",
    "commit_networkpolicy",
    "commit_configmap",
    "commit_any",
    "not_ready",
    "upstream_errors",
    "downstream_of_alerting",
    "quiet",
    "sie_error_lines",
)

MISSING_ENV = re.compile(
    r"(environment variable|env var|envvar|\benv\b)[^\n]{0,40}(not set|missing|required|empty|"
    r"undefined)|(missing|required)[^\n]{0,30}(environment variable|env var)|"
    r"\b[A-Z][A-Z0-9_]{2,}\b[^\n]{0,15}(not set|is required|must be set)",
    re.I,
)
BAD_VALUE = re.compile(
    r"\b(invalid|malformed|cannot parse|could not parse|parse error|bad value|unknown value|"
    r"strconv\.|ValueError|NumberFormatException|FormatException)\b",
    re.I,
)
CONN_ERR = re.compile(
    r"(connection refused|connection reset|no such host|ECONNREFUSED|ECONNRESET|ENOTFOUND|"
    r"code = Unavailable|transport: Error while dialing|connect: |dial tcp|no healthy upstream)",
    re.I,
)
TIMEOUT = re.compile(r"(deadline exceeded|DeadlineExceeded|timed out|timeout|i/o timeout)", re.I)
LATENCY_ALERT = re.compile(r"(latency|slow|p9\d|duration)", re.I)
LIVENESS_KILL = re.compile(r"liveness probe", re.I)


@dataclass
class TargetSignals:
    service: str
    values: dict[str, float] = field(default_factory=lambda: dict.fromkeys(FEATURES, 0.0))
    evidence_ids: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def vector(self) -> list[float]:
        return [float(self.values[f]) for f in FEATURES]


def _svc(name: str | None) -> str | None:
    return graph.service_of_pod(name) if name else None


def _hosts_in(line: str) -> set[str]:
    out = set()
    for svc in graph.services():
        if re.search(rf"\b{re.escape(svc)}(\.[a-z0-9.-]+)?(:\d+)?\b", line):
            out.add(svc)
    return out


def collect(
    incident: dict[str, Any],
    facts: list[dict[str, Any]],
    logs_by_service: dict[str, list[str]],
    sie_errors_by_service: dict[str, int] | None = None,
) -> dict[str, TargetSignals]:
    """{service: signals} for every service that appears in the incident or sits on a
    dependency path of an alerting service."""
    alerting: set[str] = set()
    for a in incident.get("alerts") or []:
        if a.get("status") != "firing":
            continue
        labels = a.get("labels") or {}
        svc = labels.get("service") or labels.get("deployment") or _svc(labels.get("pod"))
        if svc:
            alerting.add(svc)
    seen = set(alerting)
    for p in incident.get("pods") or []:
        s = _svc(p.get("name"))
        if s:
            seen.add(s)
    for s in list(seen):
        seen |= graph.downstream(s)
    seen &= graph.services() | seen
    sig = {s: TargetSignals(s) for s in sorted(seen) if s != "loadgenerator" or s in alerting}

    def bump(svc: str | None, key: str, value: float = 1.0, ev: str | None = None) -> None:
        if svc in sig:
            sig[svc].values[key] = max(sig[svc].values[key], value)
            if ev and ev not in sig[svc].evidence_ids:
                sig[svc].evidence_ids.append(ev)

    for a in incident.get("alerts") or []:
        if a.get("status") != "firing":
            continue
        labels = a.get("labels") or {}
        svc = labels.get("service") or labels.get("deployment") or _svc(labels.get("pod"))
        bump(svc, "alerting")
        if LATENCY_ALERT.search(a.get("name", "")):
            bump(svc, "latency_alert")

    ready = defaultdict(list)
    for p in incident.get("pods") or []:
        svc = _svc(p.get("name"))
        for c in p.get("containers") or []:
            ready[svc].append(bool(c.get("ready")))
            bump(svc, "restarts", min(c.get("restart_count", 0), 10) / 10)
    for svc, flags in ready.items():
        if svc in sig and flags:
            sig[svc].values["not_ready"] = round(flags.count(False) / len(flags), 3)

    for f in facts:
        subj, kind, ev = f.get("subject") or {}, f.get("kind", ""), f.get("evidence_id")
        svc = _svc(subj.get("name")) if subj.get("kind") in ("Pod", None) else subj.get("name")
        if subj.get("kind") in ("Deployment", "ReplicaSet"):
            svc = _svc(subj.get("name"))
        val = f.get("value") if isinstance(f.get("value"), dict) else {}
        if kind == "container.oom_killed":
            bump(svc, "oom", 1.0, ev)
        elif kind == "container.waiting":
            reason = val.get("reason")
            if reason == "CrashLoopBackOff":
                bump(svc, "crashloop", 1.0, ev)
            elif reason in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName"):
                bump(svc, "image_pull", 1.0, ev)
            elif reason == "CreateContainerConfigError":
                bump(svc, "config_error", 1.0, ev)
        elif kind in ("pod.pending", "event.failed_scheduling"):
            bump(svc, "pending", 1.0, ev)
        elif kind == "event.probe_failed":
            bump(svc, "probe_failed", 1.0, ev)
        elif kind == "event.killing" and LIVENESS_KILL.search(f.get("text", "")):
            bump(svc, "liveness_kill", 1.0, ev)
        elif kind == "event.failed" and re.search(
            r"pull|image|manifest unknown", f.get("text", ""), re.I
        ):
            bump(svc, "image_pull", 1.0, ev)
        elif kind == "change.commit":
            files = " ".join(val.get("files") or [])
            for s in sig:
                bump(s, "commit_any", 1.0)
                if re.search(rf"\b{re.escape(s)}\b", files):
                    bump(s, "commit_touched", 1.0, ev)
            if re.search(r"networkpolic", files, re.I):
                for s in sig:
                    bump(s, "commit_networkpolicy", 1.0)
            if re.search(r"configmap", files, re.I):
                for s in sig:
                    bump(s, "commit_configmap", 1.0)
        elif kind.startswith("log."):
            text = f.get("text", "")
            if MISSING_ENV.search(text):
                bump(svc, "missing_env_log", 1.0, ev)

    for svc, lines in logs_by_service.items():
        errs = [
            ln
            for ln in lines
            if CONN_ERR.search(ln)
            or TIMEOUT.search(ln)
            or MISSING_ENV.search(ln)
            or BAD_VALUE.search(ln)
            or "error" in ln.lower()
        ]
        bump(svc, "error_lines", round(min(1.0, math.log1p(len(errs)) / math.log1p(200)), 3))
        for ln in errs:
            if MISSING_ENV.search(ln):
                bump(svc, "missing_env_log")
            if BAD_VALUE.search(ln):
                bump(svc, "bad_value_log")
            conn, tmo = bool(CONN_ERR.search(ln)), bool(TIMEOUT.search(ln))
            if conn:
                bump(svc, "conn_err_from")
            if tmo:
                bump(svc, "timeout_from")
            for host in _hosts_in(ln) - {svc}:
                if host not in sig:
                    sig[host] = TargetSignals(host)
                if conn:
                    bump(host, "conn_err_to")
                if tmo:
                    bump(host, "timeout_to")
    for s in sig:
        ups = graph.upstream(s)
        if any(
            sig[u].values["conn_err_from"] or sig[u].values["timeout_from"] for u in ups if u in sig
        ):
            bump(s, "upstream_errors")
        if ups & alerting:
            bump(s, "downstream_of_alerting")
    for svc, n in (sie_errors_by_service or {}).items():
        bump(svc, "sie_error_lines", round(min(1.0, math.log1p(n) / math.log1p(50)), 3))
    for s in sig.values():
        v = s.values
        busy = v["oom"] + v["crashloop"] + v["image_pull"] + v["pending"] + v["probe_failed"]
        v["quiet"] = 1.0 if busy == 0 and v["error_lines"] < 0.2 and v["restarts"] == 0 else 0.0
    return sig
