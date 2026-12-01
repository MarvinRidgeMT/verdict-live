"""Post-run validation: schema, leaks, label/folder consistency, family balance."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from .config import HEALTHY_FAMILY
from .leaks import all_findings
from .plan import imbalanced
from .platform import Platform
from .store import HistoryStore


@dataclass(frozen=True)
class ValidationReport:
    n_samples: int
    family_counts: dict[str, int]
    healthy_fraction: float
    schema_errors: dict[str, list[str]] = field(default_factory=dict)
    leaks: dict[str, list[str]] = field(default_factory=dict)
    folders_without_labels: list[str] = field(default_factory=list)
    labels_without_folders: list[str] = field(default_factory=list)
    imbalanced_families: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not (
            self.schema_errors
            or self.leaks
            or self.folders_without_labels
            or self.labels_without_folders
            or self.imbalanced_families
        )

    def to_json(self) -> dict[str, Any]:
        return asdict(self) | {"passed": self.passed}

    def lines(self) -> list[str]:
        out = [f"Validation: {'PASS' if self.passed else 'FAIL'} over {self.n_samples} samples"]
        out.append(f"  schema: {len(self.schema_errors)} sample(s) with errors")
        out.append(f"  leaks: {len(self.leaks)} sample(s) with findings")
        if self.folders_without_labels or self.labels_without_folders:
            out.append(
                f"  consistency: {len(self.folders_without_labels)} folder(s) without labels, "
                f"{len(self.labels_without_folders)} label(s) without folders"
            )
        balance = "ok" if not self.imbalanced_families else f"off by >20%: {self.imbalanced_families}"
        out.append(f"  family balance: {balance}")
        out.append(f"  healthy share: {self.healthy_fraction:.0%}")
        return out


def validate_history(store: HistoryStore, platform: Platform, variant_ids: Iterable[str]) -> ValidationReport:
    variant_ids = tuple(variant_ids)
    labels = {r["sample_id"]: r for r in store.labels()}
    folders = {p.name: p for p in store.sample_dirs()}

    schema_errors: dict[str, list[str]] = {}
    leaks: dict[str, list[str]] = {}
    for sid, path in sorted(folders.items()):
        incident_path = path / "incident.json"
        try:
            incident = json.loads(incident_path.read_text(encoding="utf-8"))
            errors = list(platform.validate_incident(incident))
        except (OSError, json.JSONDecodeError) as exc:
            errors = [f"unreadable incident.json: {exc}"]
        if errors:
            schema_errors[sid] = errors
        findings = all_findings(path, variant_ids, platform.leak_findings(path))
        if findings:
            leaks[sid] = findings

    family_counts = Counter(r["family"] for sid, r in labels.items() if sid in folders)
    total = sum(family_counts.values())
    return ValidationReport(
        n_samples=len(folders),
        family_counts=dict(sorted(family_counts.items())),
        healthy_fraction=family_counts.get(HEALTHY_FAMILY, 0) / total if total else 0.0,
        schema_errors=schema_errors,
        leaks=leaks,
        folders_without_labels=sorted(set(folders) - set(labels)),
        labels_without_folders=sorted(set(labels) - set(folders)),
        imbalanced_families=imbalanced(family_counts),
    )
