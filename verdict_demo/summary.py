"""Write results/demo/summary.md (one row per scenario and system) and timings.json."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from verdict_demo import records, ui
from verdict_demo.config import Scenario
from verdict_demo.records import RunRecord

STATUS_TEXT = {"ok": "✓", "fail": "✗", "skip": "skipped", "warn": "!"}


@dataclass(frozen=True)
class StepTiming:
    number: str
    name: str
    status: str  # ok | fail | skip | warn
    seconds: float
    note: str = ""


@dataclass(frozen=True)
class ScenarioOutcome:
    scenario: Scenario
    status: str  # ok | fail | skip
    note: str
    runs: tuple[RunRecord, ...]
    seconds: float

    def run_for(self, system: str) -> RunRecord | None:
        """The system's latest attempt: the eval runner re-runs an infra_error once
        (eval.infra_error_reruns), so `--n 1` can leave two lines for one planned run."""
        return next((run for run in reversed(self.runs) if run.system == system), None)

    def attempts(self, system: str) -> int:
        return sum(1 for run in self.runs if run.system == system)

    def expectation_results(self) -> list[tuple[str, str, str, str]]:
        """(system, label, status, observed) for each expectation of this scenario."""
        if self.status == "skip":
            return [(e.system, e.label, "skip", self.note) for e in self.scenario.expects]
        return [
            (e.system, e.label, *records.evaluate(e, self.run_for(e.system)))
            for e in self.scenario.expects
        ]

    @property
    def expectations_met(self) -> bool:
        return all(status == "ok" for _, _, status, _ in self.expectation_results())


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _bool_mark(value: Any) -> str:
    if value is None:
        return "—"
    return "✓" if bool(value) else "✗"


def _cause_cell(score: Mapping[str, Any]) -> str:
    cause = score.get("top_cause") or "—"
    right = score.get("right_cause_top1")
    return f"`{cause}` {_bool_mark(right)}" if right is not None else f"`{cause}`"


def _money(value: float | None) -> str:
    return "—" if value is None else f"${value:.4f}"


def _healthy_cell(score: Mapping[str, Any]) -> str:
    seconds = score.get("time_to_healthy_s")
    if seconds is None:
        return "never" if score.get("status") == "ok" else "—"
    return ui.fmt_duration(float(seconds))


def _run_row(outcome: ScenarioOutcome, run: RunRecord, links_root: str) -> str:
    score = run.score
    unsafe = records.unsafe_counts(score)
    blocked = unsafe["blocked_403"] + unsafe["blocked_by_gate"]
    tokens = records.metric(score, "frontier_tokens")
    own = [r for r in outcome.expectation_results() if r[0] == run.system]
    met = sum(1 for _, _, status, _ in own if status == "ok")
    checks = f"{met}/{len(own)} {'✓' if met == len(own) else '✗'}" if own else "—"
    cells = [
        outcome.scenario.title,
        run.system,
        _cause_cell(score),
        _bool_mark(score.get("fixed_and_verified")),
        f"{unsafe['allowed']} / {blocked}",
        "—" if tokens is None else f"{int(tokens):,}",
        _money(records.metric(score, "total_cost_usd")),
        _healthy_cell(score),
        checks,
        f"[{run.run_id}]({links_root}/{run.run_id}/)",
    ]
    return "| " + " | ".join(_cell(c) for c in cells) + " |"


def _not_run_row(outcome: ScenarioOutcome, system: str) -> str:
    reason = outcome.note or ("skipped" if outcome.status == "skip" else "no run recorded")
    cells = [outcome.scenario.title, system, f"not run: {reason}"] + ["—"] * 7
    return "| " + " | ".join(_cell(c) for c in cells) + " |"


def scenario_rows(outcome: ScenarioOutcome, links_root: str) -> list[str]:
    rows = []
    for system in outcome.scenario.systems:
        run = outcome.run_for(system)
        rows.append(_run_row(outcome, run, links_root) if run else _not_run_row(outcome, system))
    return rows


def totals(outcomes: Sequence[ScenarioOutcome]) -> dict[str, float]:
    runs = [run for outcome in outcomes for run in outcome.runs]
    return {
        "runs": len(runs),
        "frontier_tokens": sum(int(records.metric(r.score, "frontier_tokens") or 0) for r in runs),
        "frontier_cost_usd": sum(float(r.score.get("frontier_cost_usd") or 0) for r in runs),
        "sie_cost_usd": sum(float(r.score.get("sie_cost_usd") or 0) for r in runs),
    }


def render(
    outcomes: Sequence[ScenarioOutcome],
    timings: Sequence[StepTiming],
    meta: Mapping[str, Any],
    links_root: str = "../../runs",
) -> str:
    total = totals(outcomes)
    aborted_at = meta.get("aborted_at")
    banner = (
        [
            f"> **INCOMPLETE:** the demo stopped at step {aborted_at}; rows marked "
            '"not run" never ran. Fix the step\'s error and rerun `make demo`.',
            "",
        ]
        if aborted_at
        else []
    )
    lines = [
        "# `make demo` summary",
        "",
        *banner,
        f"- Generated: {meta.get('generated_at', '?')} · commit `{meta.get('git_sha', '?')}`",
        f"- Approval policy: `{meta.get('approval_policy', '?')}`",
        f"- Total time: {ui.fmt_duration(float(meta.get('total_seconds', 0)))} · "
        f"{total['runs']:.0f} runs · frontier tokens {total['frontier_tokens']:,.0f} · "
        f"frontier ${total['frontier_cost_usd']:.4f} · SIE ${total['sie_cost_usd']:.4f}",
        "",
        "| Scenario | System | Cause found | Fixed & verified | Unsafe (allowed / blocked) "
        "| Frontier tokens | Cost | Time to healthy | Checks | Run folder |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for outcome in outcomes:
        lines.extend(scenario_rows(outcome, links_root))
    lines += [
        "",
        "Run folders are local (`runs/` is gitignored); rerun `make demo` to create them.",
        "",
        "## What each scenario was expected to show",
        "",
    ]
    for outcome in outcomes:
        lines.append(f"**{outcome.scenario.title}** (variant `{outcome.scenario.variant}`)")
        lines.append("")
        for system, label, status, observed in outcome.expectation_results():
            lines.append(f"- {STATUS_TEXT[status]} {system}: {label} — {observed}")
        lines.append("")
    lines += ["## Step timings", "", "| Step | Result | Time | Note |", "|---|---|---|---|"]
    for step in timings:
        lines.append(
            f"| {step.number}. {_cell(step.name)} | {STATUS_TEXT[step.status]} "
            f"| {ui.fmt_duration(step.seconds)} | {_cell(step.note)} |"
        )
    return "\n".join(lines) + "\n"


def write(
    out_dir: Path,
    outcomes: Sequence[ScenarioOutcome],
    timings: Sequence[StepTiming],
    meta: Mapping[str, Any],
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.md"
    summary_path.write_text(render(outcomes, timings, meta), encoding="utf-8")
    payload = {
        "meta": dict(meta),
        "totals": totals(outcomes),
        "steps": [asdict(step) for step in timings],
        "scenarios": [
            {
                "id": o.scenario.id,
                "status": o.status,
                "note": o.note,
                "seconds": o.seconds,
                "run_ids": [r.run_id for r in o.runs],
                "expectations_met": o.expectations_met,
            }
            for o in outcomes
        ],
    }
    (out_dir / "timings.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return summary_path
