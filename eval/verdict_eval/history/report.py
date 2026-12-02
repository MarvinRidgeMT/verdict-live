"""summary.json / summary.md and data/history/README.md."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from .config import README_FILE, SUMMARY_JSON, SUMMARY_MD, VALIDATION_FILE
from .profile import family_profile
from .store import HistoryStore


def sha256_of(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def disk_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) if root.exists() else 0


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def build_summary(
    store: HistoryStore, validation: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    # One row per sample: dedupe on sample_id (keep the last) and keep only finished folders.
    folders = {p.name for p in store.sample_dirs()}
    by_id = {r["sample_id"]: r for r in store.labels() if r.get("sample_id") in folders}
    labels = list(by_id.values())
    attempts = store.progress()
    latest = {r["sample_id"]: r for r in attempts}  # last attempt per sample wins
    failures = sorted(
        (
            {"sample_id": sid, "reason": r.get("reason")}
            for sid, r in latest.items()
            if r.get("status") != "ok"
        ),
        key=lambda f: f["sample_id"],
    )
    plan = store.read_plan() if store.has_plan() else None
    attempt_seconds = sum(float(r.get("duration_s") or 0) for r in attempts)
    if attempts:
        first = min(float(r["started_at"]) for r in attempts)
        last = max(float(r["started_at"]) + float(r.get("duration_s") or 0) for r in attempts)
        wall_seconds = last - first
    else:
        wall_seconds = 0.0
    return {
        "planned": plan.total if plan else None,
        "seed": plan.seed if plan else None,
        "repeats_per_variant": plan.repeats if plan else None,
        "ok": len(labels),
        "failed": len(failures),
        "pending": len({sp.sample_id for sp in plan.specs} - set(latest)) if plan else None,
        "attempts": len(attempts),
        "per_family": dict(sorted(Counter(r["family"] for r in labels).items())),
        "per_label": dict(sorted(Counter(r["label"] for r in labels).items())),
        "family_profile": family_profile(store, by_id),
        "failures": failures,
        "total_sample_minutes": round(attempt_seconds / 60, 1),
        "wall_clock_minutes": round(wall_seconds / 60, 1),
        "disk_bytes": disk_bytes(store.root),
        "labels_sha256": sha256_of(store.labels_path),
        "validation": dict(validation) if validation is not None else None,
    }


def _fmt(v: Any) -> str:
    return "-" if v is None else str(v)


def summary_markdown(s: Mapping[str, Any]) -> str:
    lines = [
        "# Training history summary",
        "",
        f"- Planned: {s['planned']} (seed {s['seed']}, K={s['repeats_per_variant']})",
        f"- OK: {s['ok']}, failed: {s['failed']}, pending: {s['pending']}, "
        f"attempts: {s['attempts']}",
        f"- Sample time: {s['total_sample_minutes']} min; "
        f"wall clock: {s['wall_clock_minutes']} min",
        f"- Disk: {human_bytes(s['disk_bytes'])}",
        f"- labels.jsonl sha256: `{s['labels_sha256']}`",
        "",
        "## Per family",
        "",
        "Alert rate on `healthy` is the false-alarm rate. Durations are successful attempts only.",
        "",
        "| family | samples | alert rate | median time to alert (s) "
        "| p50 min | p90 min | retries |",
        "|---|---:|---:|---:|---:|---:|---:|",
        *(
            f"| {f} | {p['samples']} | {_fmt(p['alert_rate'])} "
            f"| {_fmt(p['median_time_to_alert_s'])} | {_fmt(p['duration_min_p50'])} "
            f"| {_fmt(p['duration_min_p90'])} | {p['extra_attempts']} |"
            for f, p in s["family_profile"].items()
        ),
        "",
        "## Per label",
        "",
        "| label | samples |",
        "|---|---:|",
        *(f"| {lab} | {n} |" for lab, n in s["per_label"].items()),
        "",
        "## Failures",
        "",
    ]
    lines += [f"- `{f['sample_id']}`: {f['reason']}" for f in s["failures"]] or ["None."]
    v = s.get("validation")
    if v is not None:
        lines += ["", "## Validation", "", f"Passed: **{v['passed']}**", ""]
        checks = (
            "schema_errors",
            "leaks",
            "unplanned_samples",
            "duplicate_label_ids",
            "invalid_labels",
            "incomplete_samples",
            "timeline_errors",
            "folders_without_labels",
            "labels_without_folders",
        )
        lines += [f"- {c.replace('_', ' ')}: {len(v.get(c) or [])}" for c in checks]
        lines += [f"- imbalanced families: {v['imbalanced_families'] or 'none'}"]
        lines += [f"- warning: {w}" for w in v.get("warnings") or []]
    return "\n".join(lines) + "\n"


LOAD_SNIPPET = """import json
from pathlib import Path

root = Path("history")  # after: zstd -dc history-<date>.tar.zst | tar -xf -
labels = [json.loads(line) for line in (root / "labels.jsonl").open()]
for row in labels:  # sample_id, variant_id, family, label, root_cause, ...
    d = root / row["sample_id"]
    incident = json.loads((d / "incident.json").read_text())
    logs = {p.name: p.read_text() for p in (d / "logs").glob("*.log")}
    traces = json.loads((d / "traces.json").read_text())["traces"]
    metrics = json.loads((d / "metrics.json").read_text())"""


def readme_markdown(s: Mapping[str, Any], generated: date) -> str:
    counts = "\n".join(f"| {f} | {n} |" for f, n in s["per_family"].items())
    return f"""# Training history (P6)

Labelled incidents from the **train split only**, generated {generated.isoformat()}.
No frontier-model or SIE calls were made to produce it.

## Format

```
data/history/
  <sample_id>/                 # opaque id; nothing inside gives the answer away
    incident.json              # exactly what the agent receives
    logs/<pod>__<container>[__previous].log   # one file per log_pointer
    traces.json                # {{"traces": [...span trees...], "truncated": n}} (capped)
    metrics.json               # error rate, p95, restarts, memory for affected services
    timeline.json              # seconds from sample start (before the reset): t_inject_s,
                               #   first_alert_s (null if none),
                               #   incident_built_s, cleared_s
  labels.jsonl                 # the only place labels live; join on sample_id
  plan.json                    # seed, K, and the shuffled schedule (maps sample_id -> variant)
  progress.jsonl               # one line per attempt: status, reason, duration
  summary.json / summary.md
```

`labels.jsonl` fields: `sample_id`, `variant_id` (null for healthy), `family`, `label`,
`root_cause`, `split` (always `train`), `method`, `distractor`.

- **Healthy** samples (`family == "healthy"`) are windows with only the load generator running,
  about 15% of the set. An alert inside a healthy window is a false alarm and is kept.
- **Benign noise** samples come from the `benign_noise` family's train variants.
- `plan.json` also maps sample ids to variants; don't feed it to a model.

## Counts

| family | samples |
|---|---:|
{counts}

OK {s["ok"]}, failed {s["failed"]}. Details in `summary.md`.

## How to load

```python
{LOAD_SNIPPET}
```

## Integrity

`labels.jsonl` sha256: `{s["labels_sha256"]}`
"""


def write_reports(
    store: HistoryStore, validation: Mapping[str, Any] | None, today: date
) -> dict[str, Any]:
    if validation is not None:
        (store.root / VALIDATION_FILE).write_text(
            json.dumps(validation, indent=2) + "\n", encoding="utf-8"
        )
    summary = build_summary(store, validation)
    (store.root / SUMMARY_JSON).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (store.root / SUMMARY_MD).write_text(summary_markdown(summary), encoding="utf-8")
    (store.root / README_FILE).write_text(readme_markdown(summary, today), encoding="utf-8")
    return summary


def load_validation(store: HistoryStore) -> dict[str, Any] | None:
    path = store.root / VALIDATION_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
