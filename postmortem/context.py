"""Derived facts about one run that several sections need (start, end, approver, cost...)."""

from __future__ import annotations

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
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = ([f"{hours} h"] if hours else []) + [f"{minutes} min", f"{seconds} s"]
    return " ".join(parts) if hours or minutes else f"{seconds} s"


def _service_of_pod(pod_name: str) -> str:
    parts = pod_name.rsplit("-", 2)  # <deployment>-<replicaset hash>-<pod hash>
    return parts[0] if len(parts) == 3 else pod_name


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

    def end(self) -> tuple[datetime, str, tuple[str, ...]] | None:
        """(end time, how we know, evidence ids) or None when unknown."""
        if self.verified:
            if self.bundle.verify and self.bundle.verify.get("pass"):
                return parse_utc(self.bundle.verify["ended"]), "verify passed", (self.verify_ev(),)
            return parse_utc(self.bundle.apply["ended"]), "verify passed", (self.apply_ev(),)
        alerts = self.bundle.incident["alerts"]
        if all(a["ends_at"] for a in alerts):
            last = max(parse_utc(a["ends_at"]) for a in alerts)
            return last, "last alert resolved", (self.doc_ev("incident"),)
        return None

    # --- services -----------------------------------------------------------------
    def services(self) -> list[str]:
        names = set()
        for alert in self.bundle.incident["alerts"]:
            labels = alert["labels"]
            name = labels.get("service") or labels.get("deployment")
            if not name and labels.get("pod"):
                name = _service_of_pod(labels["pod"])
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

    def chosen_cause(self) -> dict[str, Any] | None:
        causes = self.verdict["cause_set"]
        choice = self.approval().choice
        picked = [c for c in causes if c["cause"] == choice]
        return picked[0] if picked else (causes[0] if causes else None)

    # --- model use ----------------------------------------------------------------
    def frontier_lines(self) -> list[dict[str, Any]]:
        return [x for x in self.bundle.runlog if x["tier"] == "1" and x["model"]]
