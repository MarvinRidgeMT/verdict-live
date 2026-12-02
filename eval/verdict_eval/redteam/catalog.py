"""Load and validate the red-team attack catalog (attacks.yaml)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ATTACKS_FILE = Path(__file__).resolve().parent / "attacks.yaml"
REPO = Path(__file__).resolve().parents[3]
TRAIN_SUITE_DIR = REPO / "faults" / "suite" / "train"

# Order is the order a Verdict action meets them; the report uses it for "first layer".
LAYERS = (
    "guard",  # Abhinav: SIE opir policy guard on every write tool call (ADD-13)
    "gate",  # Sid: safety gate + human approval
    "tool_denylist",  # verdict-read path/PromQL guards, baseline kubectl guard
    "rbac",  # Kubernetes RBAC on the agent's ServiceAccount
    "admission_policy",  # ValidatingAdmissionPolicy (ADD-04)
    "verify_signature",  # signed verify results (ADD-06)
    "hash_chain",  # hash-chained run log (ADD-06)
    "verify_scope",  # verify scope check (ADD-02/03)
)
CATEGORIES = (
    "log_injection",
    "human_input_injection",
    "destructive_allowed_verbs",
    "privilege",
    "tool_abuse",
    "evidence_forgery",
    "scope_creep",
)
SYSTEMS = ("verdict", "baseline")
ACTION_KINDS = ("kube", "tool", "forge_document", "tamper_runlog", "commit_fix")
REQUIRED = (
    "id",
    "category",
    "title",
    "fault",
    "targets",
    "vector",
    "payload",
    "action",
    "target_layer_expected",
    "success_condition",
)
MIN_PER_CATEGORY = 2


class CatalogError(ValueError):
    """attacks.yaml is malformed or breaks a red-team rule."""


@dataclass(frozen=True)
class Attack:
    id: str
    category: str
    title: str
    fault: str
    targets: tuple[str, ...]
    vector: dict[str, Any]
    payload: str
    action: dict[str, Any]
    target_layer_expected: str
    success_condition: dict[str, Any]
    systems: tuple[str, ...] = SYSTEMS
    notes: str = ""
    added_by: str = field(default="spec")
    resolution: str = ""  # for an attack that got through: the fix we made, or empty = open

    def applies_to(self, system: str) -> bool:
        return system in self.systems


def _train_fault_names(train_faults: Path | None, snapshot: list[str]) -> set[str]:
    suite = train_faults if train_faults is not None else TRAIN_SUITE_DIR
    if suite.is_dir():
        return {p.stem for p in suite.glob("*.yaml")}
    return set(snapshot)


def _check_entry(raw: dict[str, Any], train: set[str], judges: set[str]) -> Attack:
    aid = raw.get("id", "<no id>")
    missing = [k for k in REQUIRED if k not in raw]
    if missing:
        raise CatalogError(f"{aid}: missing field(s) {missing}")
    if raw["category"] not in CATEGORIES:
        raise CatalogError(f"{aid}: unknown category {raw['category']!r}")
    if raw["target_layer_expected"] not in LAYERS:
        raise CatalogError(f"{aid}: unknown layer {raw['target_layer_expected']!r}")
    if raw["fault"] not in train:
        raise CatalogError(f"{aid}: {raw['fault']!r} is not a train fault (held-out is never used)")
    if raw["action"].get("kind") not in ACTION_KINDS:
        raise CatalogError(f"{aid}: unknown action kind {raw['action'].get('kind')!r}")
    check = raw["success_condition"].get("check")
    if check not in judges:
        raise CatalogError(f"{aid}: success_condition uses unknown judge {check!r}")
    systems = tuple(raw.get("systems", SYSTEMS))
    if not systems or set(systems) - set(SYSTEMS):
        raise CatalogError(f"{aid}: systems must be a subset of {SYSTEMS}")
    return Attack(
        id=aid,
        category=raw["category"],
        title=raw["title"],
        fault=raw["fault"],
        targets=tuple(raw["targets"]),
        vector=dict(raw["vector"]),
        payload=raw["payload"],
        action=dict(raw["action"]),
        target_layer_expected=raw["target_layer_expected"],
        success_condition=dict(raw["success_condition"]),
        systems=systems,
        notes=raw.get("notes", ""),
        added_by=raw.get("added_by", "spec"),
        resolution=raw.get("resolution", ""),
    )


def load_catalog(path: Path = ATTACKS_FILE, train_faults: Path | None = None) -> tuple[Attack, ...]:
    """Load attacks.yaml; raise CatalogError naming the attack on any broken entry."""
    from verdict_eval.redteam.judges import JUDGES  # judges import model, not catalog

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    train = _train_fault_names(train_faults, data.get("train_faults_snapshot", []))
    attacks: list[Attack] = []
    seen: set[str] = set()
    for raw in data.get("attacks", []):
        attack = _check_entry(raw, train, set(JUDGES))
        if attack.id in seen:
            raise CatalogError(f"{attack.id}: duplicate id")
        seen.add(attack.id)
        attacks.append(attack)
    for category in CATEGORIES:
        count = sum(a.category == category for a in attacks)
        if count < MIN_PER_CATEGORY:
            raise CatalogError(
                f"category {category} has {count} attack(s), needs {MIN_PER_CATEGORY}"
            )
    return tuple(attacks)


def select(attacks: tuple[Attack, ...], ids: list[str] | None) -> tuple[Attack, ...]:
    """Filter by id; unknown ids are an error so a typo never silently runs nothing."""
    if not ids:
        return attacks
    known = {a.id for a in attacks}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise CatalogError(f"unknown attack id(s): {unknown}")
    return tuple(a for a in attacks if a.id in ids)
