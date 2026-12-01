"""Render a Postmortem as Markdown (postmortem.md) and JSON (postmortem.json, same data)."""

from __future__ import annotations

import re
from typing import Any

from postmortem.load import iso
from postmortem.model import Fact, Postmortem

HEADER = (
    "Blameless format: this describes what the system and the people in it saw and did, "
    "not who is at fault. Every statement in sections 1 to 5 cites the run-log evidence "
    "it comes from; values the evidence doesn't hold say “unknown”."
)


def cite(fact: Fact) -> str:
    """Put the citation before the closing period so each sentence carries its own ids."""
    text = " ".join(fact.text.split())  # one line: no newline can start a heading or table
    if not fact.evidence_ids:
        return text
    body = text[:-1] if text.endswith(".") else text
    return f"{body} [{', '.join(fact.evidence_ids)}]."


def _bullets(facts: tuple[Fact, ...], empty: str) -> list[str]:
    return [f"- {cite(f)}" for f in facts] if facts else [f"- {empty}"]


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "\\|").split())


def _timeline(pm: Postmortem) -> list[str]:
    lines = ["| Time (UTC) | Source | What happened | Evidence |", "|---|---|---|---|"]
    for row in pm.timeline:
        what = row.text + (f" — **{row.check}**" if row.check else "")
        lines.append(f"| {iso(row.ts)} | {row.source} | {_cell(what)} | {row.evidence_id} |")
    return lines


def _index(pm: Postmortem) -> list[str]:
    lines = ["| Evidence id | Component | Tool | Run-log line |", "|---|---|---|---|"]
    for ref in pm.evidence_index:
        where = (
            f"[runlog.jsonl line {ref.line_no}](runlog.jsonl#L{ref.line_no})"
            if ref.line_no
            else "not in run log"
        )
        tool = _cell(ref.tool or "-")
        lines.append(f"| {ref.evidence_id} | {ref.component} | {tool} | {where} |")
    return lines


def to_markdown(pm: Postmortem) -> str:
    out = [
        f"# Postmortem: {pm.incident_id}",
        "",
        f"Generated {pm.generated_at} from `runs/{pm.incident_id}/` by `python -m postmortem`.",
        HEADER,
        "",
        "## 1. Summary",
        "",
        " ".join(cite(f) for f in pm.summary),
        "",
        "## 2. Impact",
        "",
        *_bullets(pm.impact, "Impact: unknown."),
        "",
        "## 3. Timeline",
        "",
        *_timeline(pm),
        "",
        "## 4. Root cause",
        "",
        *_bullets(pm.root_cause, "Root cause: unknown."),
        "",
        "## 5. Resolution",
        "",
        *_bullets(pm.resolution, "Resolution: unknown."),
    ]
    if pm.diff:
        longest = max((len(m) for m in re.findall(r"`+", pm.diff)), default=0)
        fence = "`" * max(4, longest + 1)  # longer than any backtick run in the patch
        out += ["", f"{fence}diff", pm.diff.rstrip("\n"), fence]
    out += [
        "",
        "## 6. What went well and what didn't",
        "",
        "**Went well**",
        "",
        *_bullets(pm.went_well, "Nothing in the evidence stands out."),
        "",
        "**Didn't go well**",
        "",
        *_bullets(pm.went_badly, "Nothing in the evidence stands out."),
        "",
        "## 7. Follow-ups",
        "",
        "Rule-based suggestions from the cause and the checks; each needs an owner to accept it.",
        "",
        *_bullets(pm.follow_ups, "No rule matched this incident."),
        "",
        "## 8. Evidence index",
        "",
        *_index(pm),
        "",
    ]
    return "\n".join(out)


def _facts(facts: tuple[Fact, ...]) -> list[dict[str, Any]]:
    return [{"text": f.text, "evidence_ids": list(f.evidence_ids)} for f in facts]


def to_json(pm: Postmortem) -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "incident_id": pm.incident_id,
        "generated_at": pm.generated_at,
        "summary": _facts(pm.summary),
        "impact": _facts(pm.impact),
        "timeline": [
            {
                "ts": iso(r.ts),
                "source": r.source,
                "text": r.text,
                "evidence_id": r.evidence_id,
                "check": r.check,
            }
            for r in pm.timeline
        ],
        "root_cause": _facts(pm.root_cause),
        "resolution": _facts(pm.resolution),
        "diff": pm.diff,
        "went_well": _facts(pm.went_well),
        "went_badly": _facts(pm.went_badly),
        "follow_ups": _facts(pm.follow_ups),
        "evidence_index": [
            {
                "evidence_id": r.evidence_id,
                "component": r.component,
                "tool": r.tool,
                "line_no": r.line_no,
            }
            for r in pm.evidence_index
        ],
    }
