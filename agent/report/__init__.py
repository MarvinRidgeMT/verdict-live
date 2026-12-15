"""Report seam: after verdict.json is on disk, write the S4 cited report.

The full report (package `postmortem`: one cited postmortem with a merged timeline, every
sentence claim-checked against the run log) goes to `runs/<incident_id>/report.md` and
`report.json`, and report.json is handed to incident memory. Inside the agent the summary
is code-written (no model call on the agent's budget); `make report RUN=<run_id>` rebuilds
the report with the model-written summary.

If the full report can't be built (missing or invalid run files), the minimal S0 report is
written in its place and the reason printed: a report failure never replaces the verdict.
"""

from __future__ import annotations

import html
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from verdict_common.coverage import coverage_text, interval_of


def _cite(ids: list[str]) -> str:
    return " ".join(f"[{i}]" for i in ids)


def _plain(text: object) -> str:
    """Agent text made inert for Markdown (one line, no links, tables or HTML)."""
    one_line = " ".join(str(text).split())
    escaped = "".join(f"\\{ch}" if ch in "\\`*_[]|#!~" else ch for ch in one_line)
    return html.escape(escaped, quote=False)


def minimal(verdict: Mapping[str, Any], *, out_dir: Path) -> Path:
    """S0's minimal report: decision, cause set and claims with their citations."""
    lines = [
        f"# Incident {verdict['incident_id']} ({verdict['run_id']})",
        "",
        "**Not claim-checked.** Minimal report: the full cited report could not be built for this",
        "run, so the sentences below are the agent's own and nothing verified them.",
        "",
        f"**Decision:** {verdict['decision']} (tier {verdict['tier']})",
        "",
        f"## Possible causes (coverage target {verdict['coverage_level']:.0%})",
    ]
    if interval_of(verdict.get("coverage_interval")) is not None:
        text = coverage_text(verdict["coverage_level"], verdict["coverage_interval"])
        lines += ["", f"Coverage: {text}.", ""]
    for c in verdict["cause_set"] or []:
        lines.append(f"- {_plain(c['cause_label'])} ({c['score']:.2f}) {_cite(c['evidence_ids'])}")
    if not verdict["cause_set"]:
        lines.append("- none found")
    lines += ["", "## What we know"]
    lines += [f"- {_plain(c['text'])} {_cite(c['evidence_ids'])}" for c in verdict["claims"]]
    if verdict.get("error"):
        lines += ["", f"**Stopped early:** {_plain(verdict['error'])}"]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").unlink(missing_ok=True)  # never leave an older full report beside it
    path = out_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def full(run_dir: Path) -> Path:
    """The cited report for the run in `run_dir`; returns the report.md path."""
    from postmortem.load import load_run
    from postmortem.memory import write_atomic, write_memory
    from postmortem.pipeline import generate

    run_dir = run_dir.resolve()
    # The harness that started the agent chose run_dir (eval: runs/<run_id>/), so its parent is
    # the runs root; anything not directly inside a folder named runs/ is refused.
    if run_dir.parent.name != "runs":
        raise ValueError(f"run folder {run_dir} is not inside a runs/ folder")
    bundle = load_run(run_dir, runs_root=run_dir.parent)
    result = generate(bundle)
    out = bundle.incident_dir or bundle.run_dir
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / "report.json", json.dumps(result.doc, indent=2) + "\n")
    write_atomic(out / "report.md", result.markdown)
    write_memory(result.doc, bundle)
    return out / "report.md"


def write(verdict: Mapping[str, Any], *, run_dir: Path) -> Path:
    try:
        return full(run_dir)
    except Exception as exc:  # noqa: BLE001 - fall back; the verdict is already written
        print(f"[agent] full report not built ({type(exc).__name__}: {exc}); minimal report")
        print(f"[agent] report error: {exc}", file=sys.stderr)
        return minimal(verdict, out_dir=run_dir.resolve().parent / verdict["incident_id"])
