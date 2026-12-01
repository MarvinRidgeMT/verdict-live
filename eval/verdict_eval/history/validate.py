"""Post-run validation of data/history/.

Grain: one sample per sample_id. labels.jsonl is the label table (primary key
sample_id); each sample folder holds the features. Checks:

- every incident.json validates against contracts/incident.schema.json
- leak checks (train variant ids here, P4's vocabulary check via the platform)
- labels: unique key, required fields present, split == train, and
  healthy <=> no variant_id
- every labelled sample has a complete folder and every folder has a label
- timeline values are non-negative and ordered
- every sample is in the saved plan
- fault families within +/-20% of each other (healthy excluded)

The healthy share (target ~15%) is reported as a warning, not a failure.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import HEALTHY_FAMILY, HEALTHY_FRACTION
from .contract import incident_errors
from .leaks import EXPECTED_FILES, all_findings
from .package import history_fingerprint
from .plan import imbalanced
from .platform import Platform
from .store import HistoryStore

REQUIRED_LABEL_FIELDS = (
    "sample_id",
    "variant_id",
    "family",
    "label",
    "root_cause",
    "split",
    "method",
    "distractor",
)
HEALTHY_SHARE_TOLERANCE = 0.05  # warn when more than 5 points away from the target
TIMELINE_ORDER = ("sample_start_s", "t_inject_s", "incident_built_s", "cleared_s")


@dataclass(frozen=True)
class ValidationReport:
    n_samples: int
    family_counts: dict[str, int]
    healthy_fraction: float
    schema_errors: dict[str, list[str]] = field(default_factory=dict)
    leaks: dict[str, list[str]] = field(default_factory=dict)
    duplicate_label_ids: list[str] = field(default_factory=list)
    invalid_labels: dict[str, list[str]] = field(default_factory=dict)
    incomplete_samples: dict[str, list[str]] = field(default_factory=dict)
    timeline_errors: dict[str, list[str]] = field(default_factory=dict)
    folders_without_labels: list[str] = field(default_factory=list)
    labels_without_folders: list[str] = field(default_factory=list)
    unplanned_samples: list[str] = field(default_factory=list)
    imbalanced_families: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    fingerprint: str = ""  # history_fingerprint() of the data this report covers

    @property
    def passed(self) -> bool:
        return self.n_samples > 0 and not (
            self.schema_errors
            or self.leaks
            or self.duplicate_label_ids
            or self.invalid_labels
            or self.incomplete_samples
            or self.timeline_errors
            or self.folders_without_labels
            or self.labels_without_folders
            or self.unplanned_samples
            or self.imbalanced_families
        )

    def to_json(self) -> dict[str, Any]:
        return asdict(self) | {"passed": self.passed}

    def lines(self) -> list[str]:
        def n(d: Any) -> int:
            return len(d)

        balance = (
            "ok" if not self.imbalanced_families else f"off by >20%: {self.imbalanced_families}"
        )
        out = [
            f"Validation: {'PASS' if self.passed else 'FAIL'} over {self.n_samples} samples",
            f"  schema: {n(self.schema_errors)} sample(s) with errors",
            f"  leaks: {n(self.leaks)} sample(s) with findings",
            f"  labels: {n(self.duplicate_label_ids)} duplicate id(s), "
            f"{n(self.invalid_labels)} invalid row(s)",
            f"  folders: {n(self.incomplete_samples)} incomplete, "
            f"{n(self.timeline_errors)} bad timeline(s)",
            f"  join: {n(self.folders_without_labels)} folder(s) without labels, "
            f"{n(self.labels_without_folders)} label(s) without folders, "
            f"{n(self.unplanned_samples)} sample(s) not in the plan",
            f"  family balance: {balance}",
            f"  healthy share: {self.healthy_fraction:.0%}",
        ]
        return out + [f"  warning: {w}" for w in self.warnings]


def label_row_errors(row: Any) -> list[str]:
    if not isinstance(row, Mapping):
        return [f"label row is a {type(row).__name__}, not an object"]
    errors = [f"missing field {f!r}" for f in REQUIRED_LABEL_FIELDS if f not in row]
    if errors:
        return errors
    wrong_type = [
        f for f in ("sample_id", "family", "label", "split") if not isinstance(row[f], str)
    ]
    if not isinstance(row["variant_id"], str | None):
        wrong_type.append("variant_id")
    if wrong_type:
        return [f"field(s) {wrong_type} have the wrong type"]
    if row["split"] != "train":
        errors.append(f"split is {row['split']!r}, not 'train'")
    is_healthy = row["family"] == HEALTHY_FAMILY
    if is_healthy and row["variant_id"] is not None:
        errors.append("healthy sample has a variant_id")
    if not is_healthy and not row["variant_id"]:
        errors.append("fault sample has no variant_id")
    if not row["family"] or not row["label"]:
        errors.append("empty family or label")
    return errors


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def timeline_row_errors(timeline: Any) -> list[str]:
    if not isinstance(timeline, Mapping):
        return [f"timeline.json is a {type(timeline).__name__}, not an object"]
    missing = [k for k in TIMELINE_ORDER if not _is_number(timeline.get(k))]
    if missing:
        return [f"missing or non-numeric {missing}"]
    values = [float(timeline[k]) for k in TIMELINE_ORDER]
    errors = [f"{k} is negative" for k, v in zip(TIMELINE_ORDER, values, strict=True) if v < 0]
    if values != sorted(values):
        errors.append(f"out of order: {dict(zip(TIMELINE_ORDER, values, strict=True))}")
    alert = timeline.get("first_alert_s")
    if alert is not None and not _is_number(alert):
        errors.append(f"first_alert_s is {alert!r}, not a number or null")
    elif alert is not None and not (values[0] <= float(alert) <= values[-1]):
        errors.append(f"first_alert_s {alert} outside the window")
    return errors


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"unreadable {path.name}: {exc}"


def _check_folder(path: Path) -> tuple[list[str], list[str], list[str]]:
    """(missing files, schema errors, timeline errors) for one sample folder."""
    missing = sorted(EXPECTED_FILES - {p.name for p in path.iterdir()})
    incident, err = _read_json(path / "incident.json")
    if err:
        schema = [err]
    elif not isinstance(incident, Mapping):
        schema = [f"incident.json is a {type(incident).__name__}, not an object"]
    else:
        schema = incident_errors(incident)
    timeline, err = _read_json(path / "timeline.json")
    timeline_errs = [err] if err else timeline_row_errors(timeline)
    return missing, schema, timeline_errs


def _healthy_warning(fraction: float, total: int) -> list[str]:
    if total and abs(fraction - HEALTHY_FRACTION) > HEALTHY_SHARE_TOLERANCE:
        return [f"healthy share {fraction:.0%} is far from the {HEALTHY_FRACTION:.0%} target"]
    return []


def validate_history(
    store: HistoryStore, platform: Platform, variant_ids: Iterable[str]
) -> ValidationReport:
    variant_ids = tuple(variant_ids)
    fingerprint = history_fingerprint(store.root) if store.root.is_dir() else ""
    rows = store.labels()  # unparseable lines and lines without a sample_id are skipped
    raw_lines = (
        [ln for ln in store.labels_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if store.labels_path.exists()
        else []
    )
    id_counts = Counter(r["sample_id"] for r in rows)
    labels = {r["sample_id"]: r for r in rows}
    folders = {p.name: p for p in store.sample_dirs()}

    schema_errors: dict[str, list[str]] = {}
    incomplete: dict[str, list[str]] = {}
    timeline_errors: dict[str, list[str]] = {}
    leaks: dict[str, list[str]] = {}
    for sid, path in sorted(folders.items()):
        missing, schema, timeline = _check_folder(path)
        for target, value in (
            (incomplete, missing),
            (schema_errors, schema),
            (timeline_errors, timeline),
        ):
            if value:
                target[sid] = value
        findings = all_findings(path, variant_ids, platform.leak_findings(path))
        if findings:
            leaks[sid] = findings

    invalid = {sid: errs for sid, r in labels.items() if (errs := label_row_errors(r))}
    if len(raw_lines) != len(rows):
        invalid["<unreadable>"] = [
            f"{len(raw_lines) - len(rows)} label line(s) are not JSON objects with a sample_id"
        ]
    joined = {sid: r for sid, r in labels.items() if sid in folders and sid not in invalid}
    family_counts = Counter(r["family"] for r in joined.values())
    total = sum(family_counts.values())
    healthy_fraction = family_counts.get(HEALTHY_FAMILY, 0) / total if total else 0.0
    planned = {s.sample_id for s in store.read_plan().specs} if store.has_plan() else None
    unplanned = sorted((set(folders) | set(labels)) - planned) if planned is not None else []
    warnings = _healthy_warning(healthy_fraction, total)
    if planned is not None and len(joined) < len(planned):
        warnings.append(f"{len(planned) - len(joined)} of {len(planned)} planned samples missing")
    return ValidationReport(
        n_samples=len(folders),
        family_counts=dict(sorted(family_counts.items())),
        healthy_fraction=healthy_fraction,
        schema_errors=schema_errors,
        leaks=leaks,
        duplicate_label_ids=sorted(str(sid) for sid, n in id_counts.items() if n > 1),
        invalid_labels=invalid,
        incomplete_samples=incomplete,
        timeline_errors=timeline_errors,
        folders_without_labels=sorted(set(folders) - set(labels)),
        labels_without_folders=sorted(set(labels) - set(folders)),
        unplanned_samples=unplanned,
        imbalanced_families=imbalanced(family_counts),
        warnings=warnings,
        fingerprint=fingerprint,
    )
