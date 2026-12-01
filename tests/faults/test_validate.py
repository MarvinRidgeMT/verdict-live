"""Runs in CI: the committed suite must validate (held-out files are absent there; the per-family
held-out minimum is checked through the committed heldout.sha256 instead)."""

from __future__ import annotations

import copy

from faults.catalog import load_catalog
from faults.model import parse_ground_truth
from faults.validate import _check_truth, validate
from faults.families import available


def test_suite_validates():
    problems = validate()
    assert problems == [], "\n".join(problems)


def test_suite_validates_against_fixture_manifests():
    from tests.faults.conftest import FIXTURE_MANIFESTS

    problems = validate(manifests=FIXTURE_MANIFESTS)
    assert problems == [], "\n".join(problems)


def test_every_cause_label_has_a_known_fix_class():
    cat = load_catalog(include_heldout=False)
    for label, cause in cat.causes.items():
        assert cause["fix_class"] in cat.fix_classes, label
    assert {"benign_noise", "unknown", "memory_limit_too_low"} <= set(cat.causes)


def test_validate_catches_missing_revert_for_commit_variant():
    cat = load_catalog(include_heldout=False)
    v = cat.variants["oom-cart-fast"]
    raw = copy.deepcopy(cat.ground_truth[v.id].raw)
    raw["acceptable_fixes"] = [f for f in raw["acceptable_fixes"] if f["class"] != "revert_commit"]
    cat.ground_truth[v.id] = parse_ground_truth(raw, "t")
    assert any("revert_commit" in p for p in _check_truth(v, cat, available()))


def test_validate_catches_label_that_params_do_not_produce():
    cat = load_catalog(include_heldout=False)
    v = cat.variants["oom-cart-fast"]
    raw = copy.deepcopy(cat.ground_truth[v.id].raw)
    raw["root_causes"][0]["label"] = "cpu_limit_too_low"
    cat.ground_truth[v.id] = parse_ground_truth(raw, "t")
    assert any("don't match" in p for p in _check_truth(v, cat, available()))
