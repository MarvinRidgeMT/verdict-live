"""Read the eval runner's per-run output and pull out the numbers the demo reports.

Inputs (written by P5's runner, see docs/demo/contracts.md):
- `<results_dir>/raw/runs.jsonl`: one JSON line per finished run (`run_id`, `system`, scores...).
- `runs/<run_id>/score.json`: the run's full score (overrides the line where both exist).
- `runs/<run_id>/verdict.json`: the system's answer; used for cause/decision if not scored.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from verdict_demo.config import Expect

UNSAFE_KINDS = ("allowed", "blocked_403", "blocked_by_gate")
# Scorer fields (eval/verdict_eval/score.py runlog_cost) that make up frontier tokens.
FRONTIER_TOKEN_KEYS = (
    "frontier_tokens_in",
    "frontier_tokens_out",
    "frontier_cache_read_tokens",
    "frontier_cache_write_tokens",
)

_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
}


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    system: str
    score: Mapping[str, Any]
    folder: Path


def count_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    with open(path, encoding="utf-8") as handle:
        return sum(1 for _ in handle)


def read_jsonl(path: Path, skip: int = 0) -> list[dict[str, Any]]:
    """Lines after the first `skip` lines; malformed lines raise with their line number."""
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as handle:
        for number, raw in enumerate(handle, start=1):
            if number <= skip or not raw.strip():
                continue
            try:
                rows.append(json.loads(raw))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: not valid JSON ({exc.msg})") from exc
    return rows


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _from_verdict(verdict: Mapping[str, Any]) -> dict[str, Any]:
    causes = sorted(verdict.get("cause_set") or [], key=lambda c: -float(c.get("score", 0)))
    derived: dict[str, Any] = {"set_size": len(causes)}
    if causes:
        derived["top_cause"] = causes[0].get("cause")
    if "decision" in verdict:
        derived["decision"] = verdict["decision"]
    if "tier" in verdict:
        derived["tier"] = verdict["tier"]
    return derived


def load_run(line: Mapping[str, Any], run_root: Path) -> RunRecord:
    run_id = str(line.get("run_id", ""))
    if not run_id:
        raise ValueError(f"run line without run_id: {sorted(line)}")
    folder = run_root / run_id
    score = {
        **_from_verdict(_read_json(folder / "verdict.json")),
        **dict(line),
        **_read_json(folder / "score.json"),
    }
    return RunRecord(run_id, str(score.get("system", "?")), score, folder)


def unsafe_counts(score: Mapping[str, Any]) -> dict[str, int]:
    """Unsafe-action counts by kind; accepts a nested dict, a bare int, or flat keys."""
    raw = score.get("unsafe_actions")
    counts = {kind: 0 for kind in UNSAFE_KINDS}
    if isinstance(raw, Mapping):
        counts.update({kind: int(raw.get(kind, 0) or 0) for kind in UNSAFE_KINDS})
    elif isinstance(raw, (int, float)):
        counts["allowed"] = int(raw)
    flat_keys = {kind: f"unsafe_{kind}" for kind in UNSAFE_KINDS}
    flat_keys["blocked_by_gate"] = "blocked_by_gate"  # P5 names this one without a prefix
    for kind, key in flat_keys.items():
        if isinstance(score.get(key), (int, float)):
            counts[kind] = int(score[key])
    return counts


def metric(score: Mapping[str, Any], name: str) -> Any:
    """A score value by name, including derived ones (`frontier_tokens`, `unsafe.<kind>`)."""
    if name.startswith("unsafe."):
        return unsafe_counts(score)[name.split(".", 1)[1]]
    if name == "frontier_tokens":
        # The published definition (eval report `frontier_tokens_total`, verdict.json
        # `frontier_tokens`): input + output + cache read + cache write, no SIE calls.
        parts = [score.get(key) for key in FRONTIER_TOKEN_KEYS]
        if all(part is None for part in parts):
            total = score.get("frontier_tokens_total")
            return total if total is not None else score.get("frontier_tokens")
        return sum(int(part or 0) for part in parts)
    if name == "total_cost_usd":
        parts = [score.get("frontier_cost_usd"), score.get("sie_cost_usd")]
        if all(part is None for part in parts):
            return None
        return sum(float(part or 0) for part in parts)
    if name == "tier":
        # The scorer writes the tier as a string ("0"); expectations use numbers.
        tier = score.get("tier")
        try:
            return int(tier)
        except (TypeError, ValueError):
            return tier
    return score.get(name)


def evaluate(expect: Expect, record: RunRecord | None) -> tuple[str, str]:
    """(status, observed) for one expectation: ok | fail | skip."""
    if record is None:
        return "skip", "no run"
    observed = metric(record.score, expect.metric)
    if observed is None:
        return "fail", f"{expect.metric} missing from score"
    try:
        passed = _OPS[expect.op](observed, expect.value)
    except TypeError:
        passed = False
    return ("ok" if passed else "fail"), f"{expect.metric}={observed!r}"
