"""Runs in CI: the committed suite must validate (held-out files are absent there; the per-family
held-out minimum is checked through the committed heldout.sha256 instead)."""

from __future__ import annotations

import copy

from faults.catalog import load_catalog
from faults.families import available
from faults.model import parse_ground_truth
from faults.validate import _check_truth, check_against_manifests, validate


def test_suite_validates():
    problems = validate()
    assert problems == [], "\n".join(problems)


def test_suite_validates_against_fixture_manifests():
    from faults.testing import FIXTURE_MANIFESTS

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


def test_resync_check_follows_the_real_manifests(tmp_path):
    """Whether resync undoes a drift depends on the manifests: P1 backs CART_SERVICE_ADDR with
    a ConfigMap, so replacing it with a plain value makes resync fail (value + valueFrom).
    The fixture is P1-like; a copy with a plain value must be reported."""
    import shutil

    from faults.testing import FIXTURE_MANIFESTS

    cat = load_catalog(include_heldout=False)
    backed = check_against_manifests(cat, FIXTURE_MANIFESTS, check_resync=True)
    assert not any("env-frontend-cart-port" in p for p in backed)  # fixture: ConfigMap-backed
    plain_tree = tmp_path / "m"
    shutil.copytree(FIXTURE_MANIFESTS, plain_tree)
    f = plain_tree / "boutique" / "frontend.yaml"
    f.write_text(
        f.read_text().replace(
            "        - name: CART_SERVICE_ADDR\n          valueFrom:\n"
            "            configMapKeyRef:\n"
            "              name: frontend-config\n              key: CART_SERVICE_ADDR",
            "        - name: CART_SERVICE_ADDR\n          value: cartservice:7070",
        )
    )
    assert "- name: CART_SERVICE_ADDR\n          value: cartservice:7070" in f.read_text()
    plain = check_against_manifests(cat, plain_tree, check_resync=True)
    assert any("env-frontend-cart-port" in p for p in plain)


def test_heldout_count_comes_from_the_hash_file_when_files_are_absent(tmp_path, monkeypatch):
    """CI has no private held-out files: before pre-registration there is nothing to count;
    after it, the committed hash file must list >= 2 held-out specs per family."""
    from faults import paths
    from faults.validate import _check_counts

    cat = load_catalog(include_heldout=False)
    hash_file = tmp_path / "heldout.sha256"
    monkeypatch.setattr(paths, "HELDOUT_HASH_FILE", hash_file)
    assert not any("heldout.sha256" in p for p in _check_counts(cat))  # not registered yet
    hash_file.write_text("".join(f"{i:064x}  hx-{i:06x}.yaml\n" for i in range(5)))
    assert any("lists 5 held-out specs" in p for p in _check_counts(cat))
    hash_file.write_text("".join(f"{i:064x}  hx-{i:06x}.yaml\n" for i in range(30)))
    assert not any("heldout.sha256" in p for p in _check_counts(cat))
