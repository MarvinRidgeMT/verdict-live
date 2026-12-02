from __future__ import annotations

import random

import pytest

from faults import paths
from faults.authors import message_pools, render_message
from faults.catalog import load_catalog, load_yaml
from faults.engine import RESTART_ANNOTATION, clear, inject
from faults.families import benign_noise
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied, parse_quantity
from faults.testing import FIXTURE_MANIFESTS, catalog_with, variant
from faults.validate import validate
from faults.vocab import find_leaks

ADS = Target("Deployment", "boutique", "adservice", "server")
ADS_RAW = [
    {"kind": "Deployment", "namespace": "boutique", "name": "adservice", "container": "server"}
]
SERVICES = (
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "shippingservice",
    "redis-cart",
)
TRAIN_IDS = ("benign-ads-off-a", "benign-ads-off-d", "benign-ads-off-b", "benign-ads-off-c")


def _comp(params: dict, method: str = "commit") -> Component:
    return Component("benign_noise", method, (ADS,), params)


def _ads_variant(**overrides):
    base = {
        "id": "v-ads",
        "family": "benign_noise",
        "targets": ADS_RAW,
        "params": {"mode": "cpu_limit", "cpu_limit": "120m"},
        "expected_alerts": ["HighErrorRate"],
    }
    return variant(**{**base, **overrides})


def _server(doc: dict) -> dict:
    return doc["spec"]["template"]["spec"]["containers"][0]


# ------------------------------------------------------------------------------------ plan


def test_cpu_limit_plan_lowers_limit_and_drags_request_down():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [change] = benign_noise.plan(_comp({"mode": "cpu_limit", "cpu_limit": "120m"}), ADS, tree.get)
    assert change.change_kind == "cpu_down" and change.restart is None
    assert change.context == {"svc": "adservice", "value": "120m"}
    res = _server(applied(tree.get(ADS), list(change.ops)))["resources"]
    assert res["limits"]["cpu"] == "120m"
    assert parse_quantity(res["requests"]["cpu"]) <= parse_quantity(res["limits"]["cpu"])
    assert res["limits"]["memory"] == "300Mi"  # memory untouched


def test_cpu_limit_plan_refuses_a_non_decrease():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    with pytest.raises(PlanError, match="below the current limit"):
        benign_noise.plan(_comp({"mode": "cpu_limit", "cpu_limit": "300m"}), ADS, tree.get)


def test_restart_plan_is_a_pure_restart():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [change] = benign_noise.plan(_comp({"mode": "restart"}), ADS, tree.get)
    assert change.ops == () and change.new_object is None
    assert change.restart == ADS and change.change_kind == "restart"


# ------------------------------------------------------------------------------------ params


@pytest.mark.parametrize(
    "params,targets,needle",
    [
        (
            {"mode": "cpu_limit", "cpu_limit": "120m"},
            (Target("Deployment", "boutique", "emailservice", "server"),),
            "only",
        ),
        ({"mode": "restart"}, (Target("Deployment", "boutique", "frontend", "server"),), "only"),
        ({"mode": "cpu_limit", "cpu_limit": "50m"}, (ADS,), "below"),
        ({"mode": "cpu_limit", "cpu_limit": "lots"}, (ADS,), "quantity"),
        ({"mode": "cpu_limit"}, (ADS,), "quantity"),
        ({"mode": "restart", "cpu_limit": "120m"}, (ADS,), "unknown params"),
        ({"mode": "scale"}, (ADS,), "mode"),
        ({}, (ADS,), "mode"),
        ({"mode": "restart"}, (Target("Service", "boutique", "adservice"),), "Deployments"),
    ],
)
def test_check_params_rejects(params, targets, needle):
    problems = benign_noise.check_params(params, targets)
    assert problems and any(needle in p for p in problems)


@pytest.mark.parametrize(
    "params", [{"mode": "restart"}, {"mode": "cpu_limit", "cpu_limit": "150m"}]
)
def test_check_params_accepts(params):
    assert benign_noise.check_params(params, (ADS,)) == []


def test_cause_label():
    assert benign_noise.cause_label({"mode": "restart"}) in benign_noise.LABELS


# ------------------------------------------------------------------------------------ engine


def test_commit_cpu_limit_round_trip(platform, runs_dir):
    v = _ads_variant()
    baseline = platform.kube.get(ADS)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _server(platform.kube.get(ADS))["resources"]["limits"]["cpu"] == "120m"
    [commit] = rec.commits
    assert find_leaks(commit["message"]) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(ADS)["spec"] == baseline["spec"]


def test_commit_restart_bumps_annotation(platform, runs_dir):
    v = _ads_variant(params={"mode": "restart"})
    baseline = platform.kube.get(ADS)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    annotations = platform.kube.get(ADS)["spec"]["template"]["metadata"]["annotations"]
    assert RESTART_ANNOTATION in annotations
    assert find_leaks(rec.commits[0]["message"]) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(ADS)["spec"] == baseline["spec"]


def test_drift_restart_round_trip(platform, runs_dir):
    v = _ads_variant(method="drift", params={"mode": "restart"})
    baseline = platform.kube.get(ADS)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert rec.commits == () and platform.syncs == []
    assert ("restart", ADS.ref) in platform.kube.calls
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(ADS) == baseline


def test_drift_cpu_limit_round_trip(platform, runs_dir):
    v = _ads_variant(method="drift", params={"mode": "cpu_limit", "cpu_limit": "150m"})
    baseline = platform.kube.get(ADS)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert rec.commits == ()
    assert _server(platform.kube.get(ADS))["resources"]["limits"]["cpu"] == "150m"
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(ADS) == baseline


# ------------------------------------------------------------------------------------ messages


@pytest.mark.parametrize("svc", SERVICES)
def test_messages_are_clean(svc):
    templates = [t for ts in benign_noise.MESSAGES.values() for t in ts]
    templates += list(message_pools()["restart"])  # the kind restart mode uses
    for template in templates:
        text = template.format(svc=svc, value="120m")
        assert find_leaks(text) == [], text


def test_render_message_for_each_kind():
    rng = random.Random(1)
    for kind in ("cpu_down", "restart"):
        assert render_message(kind, {"svc": "adservice", "value": "120m"}, rng)


# ------------------------------------------------------------------------------------ suite files


def _own_files():
    files = [paths.TRAIN_DIR / f"{i}.yaml" for i in TRAIN_IDS]
    files += [
        p
        for p in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml"))
        if (load_yaml(p) or {}).get("family") == "benign_noise"
    ]
    return files


def test_spec_files_load_and_plan():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    files = _own_files()
    assert all(f.exists() for f in files[: len(TRAIN_IDS)])
    for f in files:
        v = parse_variant(load_yaml(f), f.name)
        assert v.family == "benign_noise"
        [comp] = v.components
        assert benign_noise.check_params(comp.params, comp.targets) == []
        changes = benign_noise.plan(comp, comp.targets[0], tree.get)
        assert any(ch.ops or ch.restart for ch in changes)
        gt_dir = paths.GROUND_TRUTH_DIR if v.split == "train" else paths.HELDOUT_GT_DIR
        gt = parse_ground_truth(load_yaml(gt_dir / f.name), f.name)
        assert gt.correct_decisions == ("no_action",)
        assert [rc.label for rc in gt.root_causes] == ["benign_noise"]
        assert gt.acceptable_fixes == ({"class": "no_action"},)


def test_validate_reports_nothing_for_our_ids():
    ids = {f.stem for f in _own_files()}
    problems = validate(load_catalog(), FIXTURE_MANIFESTS)
    ours = [p for p in problems if any(i in p for i in ids)]
    assert ours == []


def test_distractor_id_stays_available():
    v = load_catalog(include_heldout=False).variant("benign-ads-off-a")
    # the id and mode must stay for distractor users (scale_to_zero after live calibration, D1)
    assert v.split == "train" and v.components[0].params["mode"] == "scale_to_zero"


def test_scale_to_zero_plan_sets_replicas_to_zero():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [change] = benign_noise.plan(_comp({"mode": "scale_to_zero"}), ADS, tree.get)
    assert change.change_kind == "scale_down" and change.restart is None
    after = applied(tree.get(ADS), list(change.ops))
    assert after["spec"]["replicas"] == 0
    assert benign_noise.check_params({"mode": "scale_to_zero"}, (ADS,)) == []
    assert benign_noise.check_params({"mode": "scale_to_zero", "cpu_limit": "1"}, (ADS,))


def test_scale_down_messages_are_clean():
    for template in benign_noise.MESSAGES["scale_down"]:
        assert find_leaks(template.format(svc="adservice")) == []
