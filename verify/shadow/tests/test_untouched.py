"""Production-untouched check: compare snapshots of production objects taken before and after
a fix test. Generation (spec changes only) is compared where the object has one, so status
churn such as a crash-looping pod doesn't count as a change; resourceVersion otherwise."""

from __future__ import annotations

import copy

import pytest

from verify.shadow.manifests import ObjKey
from verify.shadow.untouched import (
    COMMIT_ANNOTATION,
    compare_snapshots,
    fingerprint,
    snapshot,
)


def _deployment(name="cartservice", generation=3, rv="1001", commit="abc123"):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": "boutique",
            "generation": generation,
            "resourceVersion": rv,
            "annotations": {COMMIT_ANNOTATION: commit},
        },
        "spec": {"replicas": 1},
        "status": {"availableReplicas": 1},
    }


def _configmap(name="cartservice-config", rv="2002", commit="abc123"):
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": name,
            "namespace": "boutique",
            "resourceVersion": rv,
            "annotations": {COMMIT_ANNOTATION: commit},
        },
        "data": {"REDIS_ADDR": "redis-cart:6379"},
    }


def test_fingerprint_uses_generation_when_present():
    fp = fingerprint(_deployment())
    assert (fp.generation, fp.resource_version, fp.commit) == (3, None, "abc123")


def test_fingerprint_falls_back_to_resource_version():
    fp = fingerprint(_configmap())
    assert (fp.generation, fp.resource_version, fp.commit) == (None, "2002", "abc123")


def test_fingerprint_without_commit_annotation():
    obj = _configmap()
    del obj["metadata"]["annotations"]
    assert fingerprint(obj).commit is None


def test_snapshot_keys_objects_by_kind_namespace_name():
    snap = snapshot([_deployment(), _configmap()])
    assert set(snap) == {
        ObjKey("Deployment", "boutique", "cartservice"),
        ObjKey("ConfigMap", "boutique", "cartservice-config"),
    }


def test_snapshot_rejects_items_without_kind():
    obj = _deployment()
    del obj["kind"]
    with pytest.raises(ValueError, match="kind"):
        snapshot([obj])


def test_identical_snapshots_have_no_differences():
    before = snapshot([_deployment(), _configmap()])
    after = snapshot([_deployment(), _configmap()])
    assert compare_snapshots(before, after) == []


def test_status_only_churn_on_a_deployment_is_not_a_change():
    # A crash-looping pod updates the Deployment's status: resourceVersion moves,
    # generation does not.
    churned = _deployment(rv="1777")
    churned["status"] = {"availableReplicas": 0}
    before = snapshot([_deployment()])
    after = snapshot([churned])
    assert compare_snapshots(before, after) == []


def test_spec_change_on_a_deployment_is_reported():
    before = snapshot([_deployment()])
    after = snapshot([_deployment(generation=4, rv="1800")])
    assert compare_snapshots(before, after) == [
        "Deployment boutique/cartservice: generation 3 -> 4"
    ]


def test_commit_annotation_change_is_reported():
    before = snapshot([_deployment()])
    after = snapshot([_deployment(commit="def456")])
    assert compare_snapshots(before, after) == [
        "Deployment boutique/cartservice: verdict/commit abc123 -> def456"
    ]


def test_configmap_change_is_reported_by_resource_version():
    before = snapshot([_configmap()])
    after = snapshot([_configmap(rv="2003")])
    assert compare_snapshots(before, after) == [
        "ConfigMap boutique/cartservice-config: resourceVersion 2002 -> 2003"
    ]


def test_added_and_removed_objects_are_reported():
    before = snapshot([_deployment(), _configmap()])
    after = snapshot([_deployment(), _configmap(name="new-config")])
    assert compare_snapshots(before, after) == [
        "ConfigMap boutique/cartservice-config: removed",
        "ConfigMap boutique/new-config: added",
    ]


def test_inputs_are_not_mutated():
    objects = [_deployment(), _configmap()]
    original = copy.deepcopy(objects)
    snapshot(objects)
    assert objects == original


def test_delete_and_recreate_is_reported_by_uid():
    old = _deployment()
    old["metadata"]["uid"] = "u-1"
    new = _deployment()
    new["metadata"]["uid"] = "u-2"
    assert compare_snapshots(snapshot([old]), snapshot([new])) == [
        "Deployment boutique/cartservice: uid u-1 -> u-2"
    ]


def test_label_or_annotation_change_is_reported_even_without_a_generation_bump():
    changed = _deployment()
    changed["metadata"]["labels"] = {"extra": "x"}
    diffs = compare_snapshots(snapshot([_deployment()]), snapshot([changed]))
    assert diffs == ["Deployment boutique/cartservice: labels or annotations changed"]
