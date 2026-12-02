from __future__ import annotations

import pytest

from faults.manifests import ManifestTree
from faults.model import SpecError, Target
from faults.ops import PatchError, applied, parse_quantity, pointer, set_path
from faults.testing import FIXTURE_MANIFESTS, variant
from faults.vocab import find_leaks


def test_ops_add_replace_remove_with_escaped_keys():
    doc = {"a": {"b": [1, 2]}, "m": {}}
    out = applied(
        doc,
        [
            {"op": "replace", "path": "/a/b/0", "value": 9},
            {"op": "add", "path": "/a/b/-", "value": 3},
            {"op": "add", "path": pointer("m", "kubectl.kubernetes.io/restartedAt"), "value": "x"},
            {"op": "remove", "path": "/a/b/1"},
        ],
    )
    assert out == {"a": {"b": [9, 3]}, "m": {"kubectl.kubernetes.io/restartedAt": "x"}}
    assert doc == {"a": {"b": [1, 2]}, "m": {}}  # applied() copies


def test_ops_reject_replace_of_missing_key():
    with pytest.raises(PatchError):
        applied({"a": {}}, [{"op": "replace", "path": "/a/x", "value": 1}])


def test_set_path_creates_missing_parents():
    doc = {"spec": {}}
    ops = set_path(doc, "/spec/template/metadata/annotations/k", "v")
    assert applied(doc, ops) == {"spec": {"template": {"metadata": {"annotations": {"k": "v"}}}}}


def test_parse_quantity():
    assert parse_quantity("128Mi") == 134217728
    assert parse_quantity("300m") == pytest.approx(0.3)
    assert parse_quantity("2") == 2
    with pytest.raises(ValueError):
        parse_quantity("12 cows")


def test_find_leaks_tokens():
    assert find_leaks("bump image to latest stable; room for growth") == []
    assert find_leaks("tune cartservice memory for cost savings") == []
    assert "oom" in find_leaks("fix OOM in cart")
    assert "test" in find_leaks("quick test of probes")
    assert "inject" in find_leaks("reinjected config")
    assert "latency" in find_leaks("reduce latency")
    assert find_leaks("EXTRA_LATENCY: 400ms") == []  # upstream identifier, allowlisted
    assert "oom-cart-a" in find_leaks("x oom-cart-a y", extra_terms=["oom-cart-a"])


def test_variant_parse_reports_all_problems():
    with pytest.raises(SpecError) as err:
        variant(split="dev", timeout_s=5, expected_alerts=["Nope"])
    assert len(err.value.problems) == 3


def test_manifest_roundtrip_keeps_files_byte_identical(tmp_path):
    import shutil

    root = tmp_path / "m"
    shutil.copytree(FIXTURE_MANIFESTS, root)
    tree = ManifestTree(root)
    # loadgenerator holds a long folded string that ruamel re-wraps; the injector never edits it
    # (engine.DECOY_EXCLUDE) and no variant targets it.
    files = [
        p for p in tree.files() if p.parent.name == "boutique" and p.name != "loadgenerator.yaml"
    ]
    before = {p: p.read_text() for p in files}
    for path in files:
        target_doc = next(iter(__import__("yaml").safe_load_all(path.read_text())))
        t = Target(target_doc["kind"], "boutique", target_doc["metadata"]["name"])
        tree.apply_ops(t, [])
    assert {p: p.read_text() for p in files} == before


def test_manifest_edit_is_a_small_diff(tmp_path):
    import difflib
    import shutil

    root = tmp_path / "m"
    shutil.copytree(FIXTURE_MANIFESTS, root)
    tree = ManifestTree(root)
    t = Target("Deployment", "boutique", "cartservice", "server")
    path, _ = tree.find(t)
    before = path.read_text().splitlines()
    doc = tree.get(t)
    from faults.families._common import resource_ops

    tree.apply_ops(t, resource_ops(doc, "server", "memory", limit="48Mi"))
    diff = [
        d
        for d in difflib.unified_diff(before, path.read_text().splitlines(), lineterm="")
        if d.startswith(("+", "-")) and not d.startswith(("+++", "---"))
    ]
    assert sorted(diff) == sorted(
        [
            "-            memory: 128Mi",
            "+            memory: 48Mi",
            "-            memory: 64Mi",
            "+            memory: 48Mi",
        ]
    )


def test_lookups_use_the_namespace_kustomize_assigns():
    """P1's tree holds monitoring too; a same-named object there must never be picked."""
    tree = ManifestTree(FIXTURE_MANIFESTS)
    boutique = tree.names("Deployment", "boutique")
    assert "jaeger" not in boutique and "frontend" in boutique
    assert "jaeger" in tree.names("Deployment", "monitoring")
    path, _ = tree.find(Target("Deployment", "boutique", "frontend"))
    assert path.parent.name == "boutique"
    path, _ = tree.find(Target("Deployment", "monitoring", "frontend"))
    assert path.parent.name == "monitoring"
