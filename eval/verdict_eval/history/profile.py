"""Per-family profile of a finished history, for the summary.

Joins labels.jsonl (one row per sample) with each sample's timeline.json and
with progress.jsonl (one row per attempt). For healthy samples the alert rate
is the false-alarm rate; for benign noise it shows how often noise alerts.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .store import HistoryStore


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]


def _round(v: float | None, digits: int = 1) -> float | None:
    return None if v is None else round(v, digits)


def _timeline(store: HistoryStore, sample_id: str) -> Mapping[str, Any] | None:
    path = store.root / sample_id / "timeline.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def family_profile(
    store: HistoryStore, labels: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    attempts: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in store.progress():
        attempts[row["sample_id"]].append(row)

    by_family: dict[str, list[str]] = defaultdict(list)
    for sid, row in labels.items():
        by_family[row["family"]].append(sid)

    profile: dict[str, dict[str, Any]] = {}
    for family, sids in sorted(by_family.items()):
        timelines = [t for sid in sids if (t := _timeline(store, sid)) is not None]
        alerted = [t for t in timelines if t.get("first_alert_s") is not None]
        tta = [float(t["first_alert_s"]) - float(t["t_inject_s"]) for t in alerted]
        ok_minutes = sorted(
            float(a["duration_s"]) / 60
            for sid in sids
            for a in attempts[sid]
            if a.get("status") == "ok"
        )
        profile[family] = {
            "samples": len(sids),
            "alert_rate": _round(len(alerted) / len(timelines), 3) if timelines else None,
            "median_time_to_alert_s": _round(statistics.median(tta)) if tta else None,
            "duration_min_p50": _round(_percentile(ok_minutes, 50)),
            "duration_min_p90": _round(_percentile(ok_minutes, 90)),
            "extra_attempts": sum(max(0, len(attempts[sid]) - 1) for sid in sids),
        }
    return profile
