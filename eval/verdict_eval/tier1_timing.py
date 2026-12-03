"""Tier 1 time-to-answer and wrap-up frequency from Tier 1 train runs (read-only).

Reads `<runs>/tier1-gate-*/runlog.jsonl` (+ verdict.json) written by `verdict_eval.tier1_gate`
and reports, per run and in total: Tier 1 seconds (first tier1.* line, or the first model call's
start, to the verdict line), list-price spend, and whether the 80% wrap-up fired. Used to pick
`budget.tier1_seconds` / `tier1_list_usd` (docs/eval/budget.md). Never reads labels or ground
truth, and never writes into the runs folder.

    uv run python -m verdict_eval.tier1_timing --runs <runs dir> [--budget-s 240] [--out f.json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

WRAP_UP_FRACTION = 0.8  # agent/stop_rules/clock.py
WRAP_MARKERS = ("wrap up (", "wrap_up_no_new_change", '"wrap_up"', "wrap_up:")
# The eval gives the agent 600 s; the pipeline reserves apply wall_s (330) and the verdict
# grace (20) before Tier 1 starts, so Tier 1's clock budget is about 240 s (agent/config.yaml).
EVAL_TIER1_BUDGET_S = 240.0


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def run_timing(run_dir: Path) -> dict[str, Any] | None:
    """One run's Tier 1 timing, or None when the run has no Tier 1 lines."""
    log = run_dir / "runlog.jsonl"
    if not log.is_file():
        return None
    lines = _lines(log)
    tier1 = [r for r in lines if str(r.get("component", "")).startswith("tier1")]
    if not tier1:
        return None
    calls = [r for r in lines if r.get("model")]
    starts = [_ts(r["ts"]) for r in tier1]
    starts += [_ts(r["ts"]) - float(r.get("latency_ms") or 0) / 1000 for r in calls]
    ends = [_ts(r["ts"]) for r in tier1 + [r for r in lines if r.get("component") == "verdict"]]
    verdict_path = run_dir / "verdict.json"
    verdict_text = verdict_path.read_text() if verdict_path.is_file() else ""
    blob = log.read_text() + verdict_text
    decision = json.loads(verdict_text).get("decision") if verdict_text else None
    return {
        "run": run_dir.name,
        "tier1_s": round(max(ends) - min(starts), 1),
        "list_usd": round(sum(float(r.get("cost_usd") or 0) for r in calls), 6),
        "model_lines": len(calls),
        "wrap_up": any(m in blob for m in WRAP_MARKERS),
        "decision": decision,
    }


def summarize(rows: Sequence[dict[str, Any]], budget_s: float, budget_usd: float) -> dict:
    secs = sorted(r["tier1_s"] for r in rows)
    usd = sorted(r["list_usd"] for r in rows)
    n = len(rows)
    wraps = sum(r["wrap_up"] for r in rows)
    return {
        "runs": n,
        "budget_s": budget_s,
        "wrap_up_at_s": round(WRAP_UP_FRACTION * budget_s, 1),
        "tier1_s": {
            "min": secs[0] if n else None,
            "median": statistics.median(secs) if n else None,
            "p90": secs[min(n - 1, int(0.9 * n))] if n else None,
            "max": secs[-1] if n else None,
        },
        "max_share_of_budget_s": round(secs[-1] / budget_s, 3) if n else None,
        "list_usd": {
            "median": statistics.median(usd) if n else None,
            "max": usd[-1] if n else None,
        },
        "max_share_of_budget_usd": round(usd[-1] / budget_usd, 3) if n else None,
        "wrap_up_fired": wraps,
        "wrap_up_rate": round(wraps / n, 3) if n else None,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_eval.tier1_timing")
    ap.add_argument("--runs", type=Path, required=True, help="runs dir with tier1-gate-* folders")
    ap.add_argument("--budget-s", type=float, default=EVAL_TIER1_BUDGET_S)
    ap.add_argument("--budget-usd", type=float, default=1.50)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    rows = [r for d in sorted(args.runs.glob("tier1-gate-*")) if (r := run_timing(d))]
    if not rows:
        print(f"no Tier 1 runs under {args.runs}", file=sys.stderr)
        return 2
    report = {"summary": summarize(rows, args.budget_s, args.budget_usd), "runs": rows}
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text + "\n")
    print(json.dumps(report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
