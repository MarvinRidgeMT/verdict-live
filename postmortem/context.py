"""Derived facts about one run that several sections need (start, end, approver, cost...)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from postmortem.cite import source_evidence
from postmortem.load import RunBundle, parse_utc

SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2, "none": 3}


@dataclass(frozen=True)
class Approval:
    state: str  # approved | rejected | pending
    by: str | None
    at: datetime | None
    choice: str | None
    evidence_id: str


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def fmt_duration(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    if total < 0:
        raise ValueError(f"negative duration {delta}")
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = ([f"{hours} h"] if hours else []) + [f"{minutes} min", f"{seconds} s"]
    return " ".join(parts) if hours or minutes else f"{seconds} s"


# <deployment>-<pod-template-hash>-<5 char suffix>, the names a Deployment's pods get.
_DEPLOYMENT_POD = re.compile(r"^(?P<name>.+)-[a-z0-9]{6,10}-[a-z0-9]{5}$")


def alert_end(alert: dict[str, Any]) -> datetime | None:
    """When the alert resolved, or None. Alertmanager sends 0001-01-01 for firing alerts."""
    if not alert.get("ends_at"):
        return None
    end = parse_utc(alert["ends_at"])
    return end if end >= parse_utc(alert["starts_at"]) else None


def _service_of_pod(pod_name: str, pods: list[dict[str, Any]]) -> str:
    pod = next((p for p in pods if p["name"] == pod_name), None)
    owner = (pod or {}).get("owner") or {}
    if owner.get("kind") == "Deployment":
        return owner["name"]
    if owner.get("kind") == "ReplicaSet" and (
        m := re.match(r"^(.+)-[a-z0-9]{6,10}$", owner["name"])
    ):
        return m.group(1)
    match = _DEPLOYMENT_POD.match(pod_name)
    return match.group("name") if match and not owner else pod_name


@dataclass
class Ctx:
    bundle: RunBundle
    _doc_ev: dict[str, str] = field(default_factory=dict)

    # --- evidence ids -------------------------------------------------------------
    def doc_ev(self, doc: str) -> str:
        if doc not in self._doc_ev:
            self._doc_ev[doc] = source_evidence(self.bundle, doc)
        return self._doc_ev[doc]

    def tool_ev(self, tool: str) -> str | None:
        lines = [x for x in self.bundle.runlog if x["tool"] == tool]
        return lines[-1]["evidence_id"] if lines else None

    @property
    def verdict(self) -> dict[str, Any]:
        return self.bundle.verdict

    # --- alerts and time ----------------------------------------------------------
    @property
    def alerts_by_start(self) -> list[dict[str, Any]]:
        return sorted(self.bundle.incident["alerts"], key=lambda a: parse_utc(a["starts_at"]))

    @property
    def start(self) -> datetime:
        return parse_utc(self.alerts_by_start[0]["starts_at"])

    @property
    def verified(self) -> bool:
        return bool(self.bundle.apply and self.bundle.apply.get("outcome") == "verified")

    def apply_ev(self) -> str:
        return self.tool_ev("verify.apply_and_check") or self.doc_ev("apply")

    def verify_ev(self) -> str:
        return self.tool_ev("verify.run") or self.doc_ev("verify")

    @property
    def verify_disagrees(self) -> bool:
        """apply.json says verified but verify.json says fail (or the reverse)."""
        verify = self.bundle.verify
        return bool(self.bundle.apply and verify) and bool(verify["pass"]) != self.verified

    def end(self) -> tuple[datetime, str, tuple[str, ...]] | None:
        """(end time, how we know, evidence ids) or None when unknown."""
        if self.verified:
            if self.bundle.verify and self.bundle.verify["pass"]:
                return parse_utc(self.bundle.verify["ended"]), "verify passed", (self.verify_ev(),)
            how = "apply-and-check reported verified"
            return parse_utc(self.bundle.apply["ended"]), how, (self.apply_ev(),)
        if self.bundle.apply:
            return None  # a fix was tried and not verified: the incident is still open
        ends = [alert_end(a) for a in self.bundle.incident["alerts"]]
        if all(ends):
            return max(ends), "last alert resolved", (self.doc_ev("incident"),)
        return None

    # --- services -----------------------------------------------------------------
    def services(self) -> list[str]:
        names = set()
        for alert in self.bundle.incident["alerts"]:
            labels = alert["labels"]
            name = labels.get("service") or labels.get("deployment")
            if not name and labels.get("pod"):
                name = _service_of_pod(labels["pod"], self.bundle.incident["pods"])
            if name:
                names.add(name)
        fix = self.verdict.get("fix")
        if fix:
            names.add(fix["target"]["name"])
        return sorted(names)

    def target(self) -> str | None:
        fix = self.verdict.get("fix")
        if fix:
            return fix["target"]["name"]
        services = self.services()
        return services[0] if services else None

    # --- approval -----------------------------------------------------------------
    def approval(self) -> Approval:
        record = self.bundle.approval
        if record:
            state = "approved" if record.get("approved") else "rejected"
            ev = record.get("evidence_id") or self.doc_ev("approval")
            at = parse_utc(record["at"]) if record.get("at") else None
            return Approval(state, record.get("by"), at, record.get("choice"), ev)
        inline = self.verdict.get("approval") or {}
        approved = inline.get("approved")
        state = "pending" if approved is None else ("approved" if approved else "rejected")
        at = parse_utc(inline["at"]) if inline.get("at") else None
        return Approval(state, inline.get("by"), at, None, self.doc_ev("verdict"))

    def confirmed_choice(self) -> str | None:
        """The cause a named person picked and approved; None if rejected, pending or anonymous."""
        a = self.approval()
        return a.choice if a.state == "approved" and a.by else None

    def chosen_cause(self) -> dict[str, Any] | None:
        causes = self.verdict["cause_set"]
        choice = self.confirmed_choice()
        picked = [c for c in causes if c["cause"] == choice]
        return picked[0] if picked else (causes[0] if causes else None)

    # --- model use ----------------------------------------------------------------
    def frontier_lines(self) -> list[dict[str, Any]]:
        """Frontier-model calls made while handling the incident (not writing its postmortem)."""
        return [
            x
            for x in self.bundle.runlog
            if x["tier"] == "1" and x.get("model") and not x["component"].startswith("postmortem")
        ]
