"""One merged, time-ordered incident timeline.

Sources: alerts (incident.json), human messages and voice-note segments
(human_evidence.json, ADD-01), agent actions, gate decisions and approvals (run log), and
verify results (run log). Every row cites an evidence id; every time is UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from postmortem.cite import source_evidence
from postmortem.context import alert_end
from postmortem.load import RunBundle, parse_utc

# Rows at the same instant are listed in this order (cause before effect).
SOURCE_ORDER = {
    "alert": 0,
    "human": 1,
    "platform": 2,
    "agent": 3,
    "gate": 4,
    "approval": 5,
    "verify": 6,
}
# Run-log components that are not incident events: evidence extraction and our own reads.
SKIP_COMPONENTS = ("postmortem", "sie")


@dataclass(frozen=True)
class TimelineRow:
    ts: datetime
    source: (
        str  # alert | human (chat|voice|screenshot) | platform | agent | gate | approval | verify
    )
    text: str
    evidence_id: str
    check: str | None = None  # human claims: confirmed | contradicted | unverifiable

    @property
    def order(self) -> tuple[datetime, int, str]:
        return (self.ts, SOURCE_ORDER[self.source.split(" ")[0]], self.text)


def _alert_evidence(bundle: RunBundle, name: str) -> str:
    facts = (bundle.evidence or {}).get("facts", [])
    for fact in facts:
        if fact["kind"].startswith("alert.") and fact["subject"]["name"] == name:
            return fact["evidence_id"]
    return source_evidence(bundle, "incident")


def alert_rows(bundle: RunBundle) -> list[TimelineRow]:
    rows = []
    for alert in bundle.incident["alerts"]:
        ev = _alert_evidence(bundle, alert["name"])
        summary = alert["annotations"].get("summary", "")
        text = f"{alert['name']} firing ({alert['severity']})" + (f": {summary}" if summary else "")
        rows.append(TimelineRow(parse_utc(alert["starts_at"]), "alert", text, ev))
        if end := alert_end(alert):
            rows.append(TimelineRow(end, "alert", f"{alert['name']} resolved", ev))
    return rows


def _claim_status(human: dict[str, Any], entry: dict[str, Any]) -> str | None:
    by_id = {c["evidence_id"]: c for c in human.get("claims", [])}
    ids = entry.get("claim_ids") or [entry["evidence_id"]]
    statuses = [by_id[i]["check"]["status"] for i in ids if i in by_id]
    return ", ".join(statuses) if statuses else None


def human_rows(bundle: RunBundle) -> list[TimelineRow]:
    if not bundle.human:
        return []
    rows = []
    for entry in bundle.human.get("timeline", []):
        if entry.get("source") != "human":
            continue  # alerts and agent rows come from their own sources
        channel = entry.get("channel")
        source = f"human ({channel})" if channel else "human"
        rows.append(
            TimelineRow(
                parse_utc(entry["ts"]),
                source,
                f"“{entry['text']}”",
                entry["evidence_id"],
                _claim_status(bundle.human, entry),
            )
        )
    return rows


def _runlog_row(line: dict[str, Any]) -> TimelineRow | None:
    component = line["component"]
    if component.split(".")[0] in SKIP_COMPONENTS:
        return None
    ts, ev, summary = parse_utc(line["ts"]), line["evidence_id"], line["result_summary"]
    if component.startswith("verify"):
        return TimelineRow(ts, "verify", f"{line['tool']}: {summary}", ev)
    if component.startswith("gate"):
        verb = "Allowed" if line["ok"] else "Refused"
        return TimelineRow(ts, "gate", f"{verb} ({line['tool']}): {summary}", ev)
    if component.split(".")[0] == "platform":  # incident builder etc., not the agent
        return TimelineRow(ts, "platform", f"{line['tool'] or component}: {summary}", ev)
    if component.startswith("approval"):
        return TimelineRow(ts, "approval", summary, ev)
    action = line["tool"] or line["model"] or "call"
    status = "" if line["ok"] else " (failed)"
    return TimelineRow(ts, "agent", f"{component} {action}{status}: {summary}", ev)


def runlog_rows(bundle: RunBundle) -> list[TimelineRow]:
    rows = [row for line in bundle.runlog if (row := _runlog_row(line))]
    if bundle.approval and not any(r.source == "approval" for r in rows):
        record = bundle.approval
        verb = "approved" if record.get("approved") else "rejected"
        ev = record.get("evidence_id") or source_evidence(bundle, "approval")
        text = f"{verb} by {record['by']}"
        rows.append(TimelineRow(parse_utc(record["at"]), "approval", text, ev))
    return rows


def build_timeline(bundle: RunBundle) -> list[TimelineRow]:
    rows = alert_rows(bundle) + human_rows(bundle) + runlog_rows(bundle)
    return sorted(rows, key=lambda r: r.order)
