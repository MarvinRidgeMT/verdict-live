"""Report. MINIMAL (S0): decision, cause set and claims with [ev-...] citations. S4 builds
the cited report and postmortem (sid/postmortem) with a claim checker."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _cite(ids: list[str]) -> str:
    return " ".join(f"[{i}]" for i in ids)


def write(verdict: Mapping[str, Any], *, run_dir: Path) -> Path:
    lines = [
        f"# Incident {verdict['incident_id']} ({verdict['run_id']})",
        "",
        f"**Decision:** {verdict['decision']} (tier {verdict['tier']})",
        "",
        f"## Possible causes (coverage target {verdict['coverage_level']:.0%})",
    ]
    for c in verdict["cause_set"] or []:
        lines.append(f"- {c['cause_label']} ({c['score']:.2f}) {_cite(c['evidence_ids'])}")
    if not verdict["cause_set"]:
        lines.append("- none found")
    lines += ["", "## What we know"]
    lines += [f"- {c['text']} {_cite(c['evidence_ids'])}" for c in verdict["claims"]]
    if verdict.get("error"):
        lines += ["", f"**Stopped early:** {verdict['error']}"]
    path = run_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
