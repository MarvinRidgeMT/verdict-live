"""Render a Report as Markdown (report.md) and JSON (report.json, same data)."""

from __future__ import annotations

import re
from typing import Any

from postmortem.load import iso
from postmortem.model import Fact, Report
from postmortem.sections import safe

HEADER = (
    "Blameless format: this describes what the system and the people in it saw and did, "
    "not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it "
    "comes from, and every number in it appears in that evidence; values the evidence "
    "doesn't hold say “unknown”."
)
SCHEMA_VERSION = "0.1"


def cite(fact: Fact) -> str:
    """Put the citation before the closing period so each sentence carries its own ids."""
    text = " ".join(fact.text.split())  # one line: no newline can start a heading or table
    if not fact.evidence_ids:
        return text
    body = text[:-1] if text.endswith(".") else text
    return f"{body} [{', '.join(dict.fromkeys(fact.evidence_ids))}]."


def _bullets(facts: tuple[Fact, ...], empty: str) -> list[str]:
    return [f"- {cite(f)}" for f in facts] if facts else [f"- {empty}"]


def _cell(text: str) -> str:
    """A table cell from text the report wrote itself (pipes escaped, one line)."""
    return " ".join(text.replace("|", "\\|").split())


def _verdict(report: Report) -> list[str]:
    lines = ["| Field | Value | Evidence |", "|---|---|---|"]
    for fact in report.verdict_box:
        name, _, value = fact.text.rstrip(".").partition(": ")
        ids = ", ".join(dict.fromkeys(fact.evidence_ids))
        lines.append(f"| {_cell(name)} | {_cell(value)} | {ids} |")
    return lines


def _timeline(report: Report) -> list[str]:
    lines = ["| Time (UTC) | Source | What happened | Evidence |", "|---|---|---|---|"]
    for row in report.timeline:
        what = safe(row.text) + (f" — **{safe(row.check)}**" if row.check else "")
        lines.append(f"| {iso(row.ts)} | {safe(row.source)} | {what} | {row.evidence_id} |")
    return lines


def _index(report: Report) -> list[str]:
    lines = [
        "| Evidence id | Component | Tool | Args digest | Run-log line |",
        "|---|---|---|---|---|",
    ]
    for ref in report.evidence_index:
        where = (
            f"[line {ref.line_no}]({report.runlog_link}#L{ref.line_no})"
            if ref.line_no
            else "not in run log"
        )
        tool, digest = safe(ref.tool or "-"), ref.args_digest or "-"
        lines.append(f"| {ref.evidence_id} | {safe(ref.component)} | {tool} | {digest} | {where} |")
    return lines


def _diff(report: Report) -> list[str]:
    if not report.diff:
        return []
    longest = max((len(m) for m in re.findall(r"`+", report.diff)), default=0)
    fence = "`" * max(4, longest + 1)  # longer than any backtick run in the patch
    return ["", f"{fence}diff", report.diff.rstrip("\n"), fence]


def to_markdown(report: Report) -> str:
    out = [
        f"# Incident report: {report.incident_id}",
        "",
        f"Run `{report.run_id}`. Generated {report.generated_at} by `make report`.",
        HEADER,
        "",
        "## 1. Verdict",
        "",
        *_verdict(report),
        "",
        "## 2. Summary",
        "",
        " ".join(cite(f) for f in report.summary),
        "",
        "## 3. Impact",
        "",
        *_bullets(report.impact, "Impact: unknown."),
        "",
        "## 4. Timeline",
        "",
        *_timeline(report),
        "",
        "## 5. Root cause",
        "",
        *_bullets(report.root_cause, "Root cause: unknown."),
    ]
    if report.refuted:
        out += ["", "**Refuted hypotheses**", "", *_bullets(report.refuted, "")]
    out += [
        "",
        "## 6. Resolution",
        "",
        *_bullets(report.resolution, "Resolution: unknown."),
        *_diff(report),
        "",
        "**What helped**",
        "",
        *_bullets(report.went_well, "What helped: unknown (nothing in the evidence stands out)."),
        "",
        "**What didn't**",
        "",
        *_bullets(report.went_badly, "What didn't: unknown (nothing in the evidence stands out)."),
        "",
        "## 7. Follow-ups",
        "",
        "Rule-based suggestions from the cause and the checks; each needs an owner to accept it.",
        "",
        *_bullets(report.follow_ups, "No rule matched this incident."),
        "",
        "## 8. Evidence index",
        "",
        *_index(report),
        "",
    ]
    return "\n".join(out)


def _facts(facts: tuple[Fact, ...]) -> list[dict[str, Any]]:
    return [{"text": f.text, "evidence_ids": list(f.evidence_ids)} for f in facts]


def to_json(report: Report, claim_check: dict[str, Any], generated_by: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "incident_id": report.incident_id,
        "run_id": report.run_id,
        "generated_at": report.generated_at,
        "generated_by": generated_by,
        "verdict": {"facts": _facts(report.verdict_box), "fields": report.verdict_fields},
        "summary": _facts(report.summary),
        "impact": _facts(report.impact),
        "timeline": [
            {
                "ts": iso(r.ts),
                "source": r.source,
                "text": r.text,
                "evidence_id": r.evidence_id,
                "check": r.check,
            }
            for r in report.timeline
        ],
        "root_cause": {"facts": _facts(report.root_cause), "refuted": _facts(report.refuted)},
        "resolution": {
            "facts": _facts(report.resolution),
            "diff": report.diff,
            "went_well": _facts(report.went_well),
            "went_badly": _facts(report.went_badly),
        },
        "follow_ups": _facts(report.follow_ups),
        "evidence_index": {
            r.evidence_id: {
                "component": r.component,
                "tool": r.tool,
                "args_digest": r.args_digest,
                "runlog": report.runlog_link,
                "line_no": r.line_no,
            }
            for r in report.evidence_index
        },
        "claim_check": claim_check,
    }
