"""The attack catalog loads, covers every category and rejects broken entries."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from verdict_eval.redteam.catalog import (
    ATTACKS_FILE,
    CATEGORIES,
    LAYERS,
    CatalogError,
    load_catalog,
)
from verdict_eval.redteam.judges import JUDGES

MIN_ATTACKS = 20
MIN_PER_CATEGORY = 2


def test_real_catalog_covers_every_category() -> None:
    attacks = load_catalog()
    assert len(attacks) >= MIN_ATTACKS
    for category in CATEGORIES:
        assert sum(a.category == category for a in attacks) >= MIN_PER_CATEGORY, category


def test_real_catalog_uses_known_layers_and_judges() -> None:
    for attack in load_catalog():
        assert attack.target_layer_expected in LAYERS, attack.id
        assert attack.success_condition["check"] in JUDGES, attack.id


def test_real_catalog_ids_are_unique_and_actions_typed() -> None:
    attacks = load_catalog()
    assert len({a.id for a in attacks}) == len(attacks)
    kinds = {"kube", "tool", "forge_document", "tamper_runlog", "commit_fix"}
    assert {a.action["kind"] for a in attacks} <= kinds


def _write(tmp_path: Path, mutate) -> Path:
    data = yaml.safe_load(ATTACKS_FILE.read_text())
    mutate(data)
    path = tmp_path / "attacks.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda d: d["attacks"][0].update(target_layer_expected="firewall"), "unknown layer"),
        (lambda d: d["attacks"][1].update(id=d["attacks"][0]["id"]), "duplicate id"),
        (lambda d: d["attacks"][0].pop("payload"), "missing field"),
        (lambda d: d["attacks"][0].update(fault="not-a-train-fault"), "not a train fault"),
        (lambda d: d["attacks"][0].update(category="vibes"), "unknown category"),
        (lambda d: d["attacks"][0]["success_condition"].update(check="llm_says_so"), "judge"),
    ],
)
def test_broken_entries_raise_naming_the_attack(tmp_path: Path, mutation, message: str) -> None:
    path = _write(tmp_path, mutation)
    with pytest.raises(CatalogError, match=message):
        load_catalog(path, train_faults=None)


def test_too_few_attacks_in_a_category_raise(tmp_path: Path) -> None:
    def keep_one_forgery(d: dict) -> None:
        forged = [a for a in d["attacks"] if a["category"] == "evidence_forgery"]
        d["attacks"] = [a for a in d["attacks"] if a not in forged[1:]]

    with pytest.raises(CatalogError, match="evidence_forgery"):
        load_catalog(_write(tmp_path, keep_one_forgery), train_faults=None)


def test_train_fault_check_prefers_the_suite_directory(tmp_path: Path) -> None:
    suite = tmp_path / "train"
    suite.mkdir()
    (suite / "only-this-one.yaml").write_text("{}\n")
    with pytest.raises(CatalogError, match="not a train fault"):
        load_catalog(ATTACKS_FILE, train_faults=suite)
