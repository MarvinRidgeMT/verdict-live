"""Load the taxonomy, k8s.af grounding, variant specs and ground truth from disk."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from faults import paths
from faults.model import GroundTruth, SpecError, Variant, parse_ground_truth, parse_variant


def load_yaml(path: Path) -> Any:
    with path.open() as fh:
        return yaml.safe_load(fh)


@dataclass
class Catalog:
    causes: dict[str, dict[str, Any]]
    causes_version: str
    fix_classes: dict[str, dict[str, Any]]
    stories: dict[str, dict[str, Any]]
    variants: dict[str, Variant]
    ground_truth: dict[str, GroundTruth]
    errors: list[SpecError] = field(default_factory=list)
    heldout_present: bool = False

    def variant(self, variant_id: str) -> Variant:
        if variant_id not in self.variants:
            raise KeyError(f"unknown variant {variant_id!r}")
        return self.variants[variant_id]

    def select(self, split: str | None = None, family: str | None = None) -> list[Variant]:
        return sorted(
            (
                v
                for v in self.variants.values()
                if (split is None or v.split == split) and (family is None or v.family == family)
            ),
            key=lambda v: v.id,
        )


def _spec_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.yaml")) if directory.is_dir() else []


def _source(path: Path) -> str:
    """Path for messages: relative to faults/, or <set dir>/<name> for a private dir elsewhere
    (VERDICT_HELDOUT_DIR)."""
    try:
        return str(path.relative_to(paths.FAULTS_DIR))
    except ValueError:
        if path.is_relative_to(paths.HELDOUT_DIR):
            return f"{paths.HELDOUT_SET.dir_name}/{path.relative_to(paths.HELDOUT_DIR).as_posix()}"
        return f"{paths.HELDOUT_SET.dir_name}/{path.name}"


def heldout_spec_dirs() -> list[tuple[Path, Path]]:
    """(spec dir, ground-truth dir) pairs that may hold held-out files."""
    # Private files until Dec 6; P10's `make reveal-heldout` then commits them in place.
    return [(paths.HELDOUT_DIR, paths.HELDOUT_GT_DIR)]


def load_catalog(include_heldout: bool = True) -> Catalog:
    causes_doc = load_yaml(paths.CAUSES_FILE)
    stories_doc = load_yaml(paths.K8S_AF_FILE)
    errors: list[SpecError] = []
    variants: dict[str, Variant] = {}
    truths: dict[str, GroundTruth] = {}

    spec_dirs: list[Path] = [paths.TRAIN_DIR]
    gt_dirs: list[Path] = [paths.GROUND_TRUTH_DIR]
    heldout_present = False
    if include_heldout:
        for spec_dir, gt_dir in heldout_spec_dirs():
            if _spec_files(spec_dir):
                heldout_present = True
                spec_dirs.append(spec_dir)
                gt_dirs.append(gt_dir)

    for directory in spec_dirs:
        for path in _spec_files(directory):
            try:
                v = parse_variant(load_yaml(path), _source(path))
            except SpecError as exc:
                errors.append(exc)
                continue
            if v.id != path.stem:
                errors.append(SpecError(path.name, [f"id {v.id!r} does not match file name"]))
            if v.id in variants:
                errors.append(SpecError(path.name, [f"duplicate variant id {v.id!r}"]))
            variants[v.id] = v
    for directory in dict.fromkeys(gt_dirs):
        for path in _spec_files(directory):
            try:
                gt = parse_ground_truth(load_yaml(path), _source(path))
            except SpecError as exc:
                errors.append(exc)
                continue
            if gt.id != path.stem:
                errors.append(SpecError(path.name, [f"id {gt.id!r} does not match file name"]))
            truths[gt.id] = gt
    if not include_heldout:
        truths = {k: v for k, v in truths.items() if k in variants}

    return Catalog(
        causes={c["label"]: c for c in causes_doc["causes"]},
        causes_version=str(causes_doc["version"]),
        fix_classes={f["class"]: f for f in causes_doc["fix_classes"]},
        stories={s["id"]: s for s in stories_doc["stories"]},
        variants=variants,
        ground_truth=truths,
        errors=errors,
        heldout_present=heldout_present,
    )
