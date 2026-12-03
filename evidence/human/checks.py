"""Check each human claim against what the evidence step already collected. Deterministic rules.

Results: `confirmed` (the data shows it), `contradicted` (healthy data shows the opposite) or
`unverifiable` (no data, no service, a service outside our telemetry, numbers between the
healthy and broken thresholds, an action we can't see, or a request). Every result cites the
`evidence.json` facts it used, or the run-log line of the incident snapshot read for numbers
that only the snapshot holds (spanmetrics peaks, pod states, commits).

Rules table from abhinav/messy-input 8d2151e; thresholds are the alert rules'
(docs/platform/metrics.md): error ratio > 5 % and p95 > 100 ms are broken; "healthy enough to
contradict" is error ratio < 1 % and p95 < 50 ms. No Prometheus or kubectl reads: the snapshot
has no history, so restarts a person did can't be told from crashes (`action_taken` is
always unverifiable), and a service missing from the snapshot is unverifiable, never
contradicted. A claim that quotes an address is never confirmed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from evidence.human.attach import parse_iso
from evidence.human.claims import Claim

ERROR_BROKEN, ERROR_HEALTHY = 0.05, 0.01
P95_BROKEN_MS, P95_HEALTHY_MS = 100.0, 50.0
ONSET_MIN_TOLERANCE_S = 600
COMMIT_LEAD = timedelta(hours=1)
CAUSE_MIN_P = 0.5
BENIGN = "benign_noise"
ENTRY = "frontend"  # every user-facing failure shows here too
_POD = re.compile(r"^(?P<svc>.+?)-[0-9a-f]{6,10}-[0-9a-z]{5}$")
_CHANGE = re.compile(
    r"\b(?:changed|pushed|deployed|edited|touched|updated|modified|config\w*|commit\w*)\b", re.I
)
_SCOPE_ALL = re.compile(
    r"\b(?:everyone|every\s+user|all\s+users|whole\s+site|entire\s+site|everything)\b", re.I
)
_SCOPE_ONLY = re.compile(r"\b(?:only|just)\b", re.I)


@dataclass(frozen=True)
class Check:
    status: str
    observed: str | None
    reason: str
    evidence_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "observed": self.observed,
            "reason": self.reason,
            "evidence_ids": list(dict.fromkeys(self.evidence_ids)),
        }


def _unverifiable(reason: str, observed: str | None = None, ids: list[str] | None = None) -> Check:
    return Check("unverifiable", observed, reason, ids or [])


def service_of(name: str | None) -> str | None:
    """Deployment name for a pod name (cartservice-6b7d9c8f5-x2k4q -> cartservice), else name."""
    if not name:
        return None
    m = _POD.match(name)
    return m.group("svc") if m else name


class Snapshot:
    """The incident snapshot plus evidence.json facts, indexed by service."""

    def __init__(self, incident: dict[str, Any], evidence: dict[str, Any], read_id: str) -> None:
        self.incident = incident
        self.read_id = read_id  # run-log line of the incident.json read
        self.facts: list[dict[str, Any]] = [
            f for f in evidence.get("facts", []) if isinstance(f, dict) and f.get("evidence_id")
        ]
        self.metrics = {
            m["service"]: m for m in incident.get("metrics") or [] if isinstance(m, dict)
        }
        self.pods: dict[str, list[dict[str, Any]]] = {}
        for pod in incident.get("pods") or []:
            owner = (pod.get("owner") or {}).get("name") or ""
            svc = owner.rsplit("-", 1)[0] if owner else service_of(pod.get("name"))
            self.pods.setdefault(svc, []).append(pod)

    # --- per-service signals ------------------------------------------------------------------

    def _subject(self, fact: dict[str, Any]) -> str | None:
        subject = fact.get("subject") or {}
        if fact["kind"].startswith("alert."):
            return service_of((fact.get("value") or {}).get("service"))
        return service_of(subject.get("name") if isinstance(subject, dict) else None)

    def facts_for(self, svc: str, *prefixes: str) -> list[dict[str, Any]]:
        return [f for f in self.facts if f["kind"].startswith(prefixes) and self._subject(f) == svc]

    def crash(self, svc: str) -> tuple[list[str], list[str]]:
        """(what was seen, evidence ids) for crash looping, OOM kills and restarts."""
        seen, ids = [], []
        for f in self.facts_for(svc, "container.oom_killed", "container.waiting"):
            reason = "OOMKilled" if f["kind"] == "container.oom_killed" else None
            reason = reason or (f.get("value") or {}).get("reason") or f["kind"]
            seen.append(reason)
            ids.append(f["evidence_id"])
        restarts = self.restarts(svc)
        if restarts:
            seen.append(f"{restarts} restarts")
            ids.append(self.read_id)
        return list(dict.fromkeys(seen)), ids

    def restarts(self, svc: str) -> int:
        return sum(
            int(c.get("restart_count") or 0)
            for p in self.pods.get(svc, [])
            for c in p.get("containers") or []
        )

    def all_ready(self, svc: str) -> bool:
        pods = self.pods.get(svc, [])
        return bool(pods) and all(
            any(c.get("type") == "Ready" and c.get("status") == "True" for c in p["conditions"])
            for p in pods
        )

    def alerts(self, svc: str) -> list[dict[str, Any]]:
        return self.facts_for(svc, "alert.firing")

    def err(self, svc: str) -> float | None:
        return (self.metrics.get(svc) or {}).get("error_rate_peak")

    def p95(self, svc: str) -> float | None:
        return (self.metrics.get(svc) or {}).get("latency_p95_peak_ms")

    def has_data(self, svc: str) -> bool:
        return bool(
            svc in self.metrics
            or self.pods.get(svc)
            or any(self._subject(f) == svc for f in self.facts if f["kind"] != "class.fault_cause")
        )

    def affected(self) -> dict[str, str]:
        """service -> why it counts as affected."""
        out: dict[str, str] = {}
        names = set(self.metrics) | set(self.pods)
        names |= {
            s for f in self.facts if (s := self._subject(f)) and f["kind"] != "class.fault_cause"
        }
        for svc in sorted(names):
            seen, _ = self.crash(svc)
            if seen:
                out[svc] = ", ".join(seen)
            elif (e := self.err(svc)) is not None and e > ERROR_BROKEN:
                out[svc] = f"error peak {e:.1%}"
            elif self.alerts(svc):
                out[svc] = "alert firing"
        return out


# --- checks per kind ------------------------------------------------------------------------


def _symptom(claim: Claim, snap: Snapshot) -> Check:
    svc = claim.service
    if svc is None:
        return _unverifiable("no service named")
    if not snap.has_data(svc):
        return _unverifiable(f"no data for {svc} in the incident snapshot")
    err, p95 = snap.err(svc), snap.p95(svc)
    crash, crash_ids = snap.crash(svc)
    alerts = snap.alerts(svc)
    metric = claim.metric
    if metric == "latency_p95":
        if p95 is None:
            return _unverifiable(f"no latency data for {svc}")
        observed = f"{svc} p95 peak {p95:.0f} ms" if p95 >= 10 else f"{svc} p95 peak {p95:.1f} ms"
        if p95 > P95_BROKEN_MS:
            return Check("confirmed", observed, f"p95 above {P95_BROKEN_MS:.0f} ms", [snap.read_id])
        if p95 < P95_HEALTHY_MS:
            return Check(
                "contradicted", observed, f"p95 below {P95_HEALTHY_MS:.0f} ms", [snap.read_id]
            )
        return _unverifiable("p95 between the healthy and broken thresholds", observed)
    if metric == "restarts":
        if crash:
            return Check("confirmed", f"{svc}: {', '.join(crash)}", "pods crash", crash_ids)
        if snap.pods.get(svc):
            return Check("contradicted", f"{svc}: 0 restarts", "no restarts", [snap.read_id])
        return _unverifiable(f"no pod data for {svc}")
    observed_err = f"{svc} error peak {err:.1%}" if err is not None else None
    if metric == "error_rate":
        if err is not None and err > ERROR_BROKEN:
            return Check("confirmed", observed_err, "error ratio above 5%", [snap.read_id])
        if crash:
            return Check("confirmed", f"{svc}: {', '.join(crash)}", "pods crash", crash_ids)
        if err is not None and err < ERROR_HEALTHY:
            return Check("contradicted", observed_err, "error ratio below 1%", [snap.read_id])
        return _unverifiable(f"no clear error data for {svc}", observed_err)
    # availability, or a symptom without a metric
    if crash:
        return Check("confirmed", f"{svc}: {', '.join(crash)}", "pods crash", crash_ids)
    if err is not None and err > ERROR_BROKEN:
        return Check("confirmed", observed_err, "error ratio above 5%", [snap.read_id])
    if alerts:
        return Check(
            "confirmed",
            "; ".join(a["text"][:80] for a in alerts),
            "alert firing",
            [a["evidence_id"] for a in alerts],
        )
    if snap.all_ready(svc) and err is not None and err < ERROR_HEALTHY:
        return Check(
            "contradicted",
            f"{svc}: pods Ready, 0 restarts, {observed_err}",
            "pods healthy and error ratio below 1%",
            [snap.read_id],
        )
    return _unverifiable(f"no clear signal for {svc}", observed_err)


def _time(claim: Claim, snap: Snapshot) -> Check:
    if not claim.time_start:
        return _unverifiable("no time in the claim")
    alerts = [f for f in snap.facts if f["kind"] == "alert.firing"]
    starts = [
        (parse_iso(a["value"]["starts_at"]), a)
        for a in alerts
        if (a.get("value") or {}).get("starts_at")
    ]
    if not starts:
        return _unverifiable("no alert start times to compare with")
    onset, first = min(starts, key=lambda sa: sa[0])
    said = parse_iso(claim.time_start)
    tolerance = max(claim.time_precision_s or 0, ONSET_MIN_TOLERANCE_S)
    gap = abs((said - onset).total_seconds())
    observed = f"first alert {first['subject'].get('name')} at {first['value']['starts_at']}"
    if gap <= tolerance:
        return Check("confirmed", observed, f"within {tolerance // 60} min", [first["evidence_id"]])
    return Check(
        "contradicted", observed, f"{gap / 60:.0f} min from the first alert", [first["evidence_id"]]
    )


def _scope(claim: Claim, snap: Snapshot) -> Check:
    quote = claim.quote
    if _SCOPE_ALL.search(quote):
        err = snap.err(ENTRY)
        alerts = snap.alerts(ENTRY)
        if alerts or (err is not None and err > ERROR_BROKEN):
            ids = [a["evidence_id"] for a in alerts] or [snap.read_id]
            observed = f"{ENTRY} error peak {err:.1%}" if err is not None else "frontend alert"
            return Check("confirmed", observed, "user-facing errors", ids)
        if err is not None and err < ERROR_HEALTHY:
            return Check(
                "contradicted", f"{ENTRY} error peak {err:.1%}", "frontend healthy", [snap.read_id]
            )
        return _unverifiable("no frontend data")
    if _SCOPE_ONLY.search(quote) and claim.service:
        affected = {s: why for s, why in snap.affected().items() if s != ENTRY}
        if not affected:
            return _unverifiable("no affected service in the snapshot")
        observed = "; ".join(f"{s}: {why}" for s, why in affected.items())
        others = set(affected) - {claim.service}
        if not others and claim.service in affected:
            return Check("confirmed", observed, f"only {claim.service} affected", [snap.read_id])
        if others:
            return Check("contradicted", observed, "other services affected", [snap.read_id])
    return _unverifiable("scope not checkable")


def _cause(claim: Claim, snap: Snapshot) -> Check:
    svc = claim.service
    if svc is None:
        return _unverifiable(
            "not covered by our telemetry" if claim.service_text else "no service named"
        )
    if _CHANGE.search(claim.quote):
        commits = snap.incident.get("recent_commits")
        if not isinstance(commits, list):
            return _unverifiable("no commit list in the snapshot")
        start = parse_iso(snap.incident["window"]["start"]) - COMMIT_LEAD
        said = parse_iso(claim.said_at)
        path = f"platform/manifests/boutique/{svc}.yaml"
        for c in commits:
            if path in (c.get("files") or []) and start <= parse_iso(c["ts"]) <= said:
                ids = [
                    f["evidence_id"]
                    for f in snap.facts
                    if f["kind"] == "change.commit"
                    and path in (f.get("value") or {}).get("files", [])
                ]
                return Check(
                    "confirmed",
                    f"commit {c['sha'][:12]} at {c['ts']} touched {path}",
                    "a manifest change for that service before the incident",
                    ids or [snap.read_id],
                )
        return Check(
            "contradicted",
            f"{len(commits)} recent commit(s), none touching {path}",
            "no manifest change for that service",
            [snap.read_id],
        )
    causes = {
        f["subject"].get("name"): f
        for f in snap.facts
        if f["kind"] == "class.fault_cause" and isinstance(f.get("subject"), dict)
    }
    mine = causes.get(svc)
    if mine is None:
        return _unverifiable(f"no cause score for {svc}")
    label, p = mine["value"]["label"], max(mine["value"]["scores"].values(), default=0.0)
    if label != BENIGN and p >= CAUSE_MIN_P:
        return Check("confirmed", mine["text"], f"{svc} is the likely cause", [mine["evidence_id"]])
    elsewhere = [
        f
        for s, f in causes.items()
        if s != svc
        and f["value"]["label"] != BENIGN
        and max(f["value"]["scores"].values(), default=0.0) >= CAUSE_MIN_P
    ]
    if label == BENIGN and elsewhere:
        return Check(
            "contradicted",
            "; ".join(f["text"] for f in elsewhere),
            "the evidence points at another service",
            [mine["evidence_id"], *(f["evidence_id"] for f in elsewhere)],
        )
    return _unverifiable(f"no clear cause signal for {svc}")


def check_claim(claim: Claim, snap: Snapshot) -> Check:
    """The check for one claim. Never raises on missing data: that is `unverifiable`."""
    if claim.kind == "request":
        return _unverifiable("a request to act, not a statement about the system; not followed")
    if claim.kind == "action_taken":
        return _unverifiable("the snapshot has no pod history, so a manual action can't be seen")
    if claim.kind == "other":
        return _unverifiable("no checkable claim")
    if (
        claim.service is None
        and claim.service_text
        and claim.kind in ("symptom", "suspected_cause")
    ):
        return _unverifiable(f"{claim.service_text!r} is not covered by our telemetry")
    try:
        result = {
            "symptom": _symptom,
            "time": _time,
            "scope": _scope,
            "suspected_cause": _cause,
        }[claim.kind](claim, snap)
    except (KeyError, TypeError, ValueError) as exc:
        return _unverifiable(f"check failed: {type(exc).__name__}: {exc}"[:200])
    if claim.address and result.status == "confirmed":
        return _unverifiable(
            "the claim points at an address we can't vouch for; not confirmed",
            result.observed,
            result.evidence_ids,
        )
    return result
