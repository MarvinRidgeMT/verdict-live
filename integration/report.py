"""One-screen E2E report: each step with timing, real vs mock parts, outcome, where to look."""

from __future__ import annotations

from typing import Any

from integration.steps import short_path

MARK = {"ok": "✓", "fail": "✗", "skip": "–"}
RULE = "─" * 72
DETAIL_CHARS = 110


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def _steps(result: Any) -> list[str]:
    lines = []
    for s in result.steps:
        secs = f"{s.seconds:6.1f}s" if s.status != "skip" else "       "
        detail = s.detail if len(s.detail) <= DETAIL_CHARS else s.detail[: DETAIL_CHARS - 1] + "…"
        lines.append(f" {MARK[s.status]} {s.name:<13}{secs}  {detail}")
    return lines


def _outcome(result: Any) -> list[str]:
    f = result.facts
    score = f.get("score")
    scored = ", ".join(f"{k}={v}" for k, v in score.items()) if score else "unscored"
    commit = f" (commit {f['commit'][:7]})" if f.get("commit") else ""
    contract = f" ({f['verify_contract']})" if f.get("verify_contract") else ""
    parts = "  ".join(f"{k}={v}" for k, v in (f.get("parts") or {}).items())
    return [
        f"parts:  {parts}",
        f"cause:  {f.get('cause') or '—'}  decision: {f.get('decision') or '—'}  "
        f"tier: {f.get('tier') or '—'}  [{scored}]",
        f"fixed:  {_yes(f.get('fixed', False))}{commit}   "
        f"verified: {_yes(f.get('verified', False))}{contract}",
        f"frontier: {f.get('frontier_tokens', 0)} tokens, ${f.get('cost_usd', 0):.4f}",
    ]


def _dirty_banner(result: Any) -> list[str]:
    if not getattr(result, "cluster_dirty", False):
        return []
    return [
        f"⚠ CLUSTER LEFT DIRTY: faults clear failed for {result.run_id}; run "
        f"`scripts/with-cluster-lock uv run python -m faults clear {result.run_id}`"
    ]


def render_report(result: Any) -> str:
    verdict = "PASS" if result.passed else "FAIL"
    modes = "  ".join(f"{k}: {v}" for k, v in result.modes.items()) or "components unresolved"
    lines = [
        f"Verdict Live E2E  {result.run_id}  {result.started}  {verdict}",
        *_dirty_banner(result),
        f"fault: {result.fault}   {modes}   approval: {result.approval_policy}",
        RULE,
        *_steps(result),
        RULE,
        *_outcome(result),
        "run folder: "
        + (short_path(result.run_dir) if result.run_dir.exists() else "none (no incident)"),
        f"operator record: {short_path(result.results_dir / 'e2e.json')} (logs, score, report)",
    ]
    failure = result.first_failure
    if failure:
        where = f", log {short_path(failure.log)}" if failure.log else ""
        lines.append(f"first failure: {failure.name} — {failure.component}{where}")
    return "\n".join(lines)
