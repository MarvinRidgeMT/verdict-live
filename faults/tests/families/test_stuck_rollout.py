from __future__ import annotations

import pytest

from faults import paths
from faults.catalog import load_yaml
from faults.engine import clear, inject
from faults.families import stuck_rollout as fam
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied, parse_quantity
from faults.testing import FIXTURE_MANIFESTS, catalog_with, variant
from faults.validate import validate
from faults.vocab import find_leaks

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
    "redis-cart",
    "shippingservice",
)
OB = "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo"


def _target(name: str, cont: str = "server") -> Target:
    return Target("Deployment", "boutique", name, cont)


def _plan(name: str, params: dict, cont: str = "server"):
    tree = ManifestTree(FIXTURE_MANIFESTS)
    t = _target(name, cont)
    comp = Component("stuck_rollout", "commit", (t,), params)
    changes = fam.plan(comp, t, tree.get)
    return tree.get(t), changes


def _cont(doc: dict) -> dict:
    return doc["spec"]["template"]["spec"]["containers"][0]


# ------------------------------------------------------------------------------------ plan


def test_image_tag_replaces_only_the_tag():
    doc, (ch,) = _plan("paymentservice", {"mode": "image_tag", "tag": "0.10.7"})
    after = applied(doc, list(ch.ops))
    assert _cont(after)["image"] == f"{OB}/paymentservice:0.10.7"
    assert len(ch.ops) == 1 and ch.change_kind == "image_bump"
    assert ch.context == {"svc": "paymentservice", "tag": "0.10.7"}
    assert fam.cause_label({"mode": "image_tag"}) == "bad_image_tag"


def test_image_tag_on_redis_container():
    doc, (ch,) = _plan("redis-cart", {"mode": "image_tag", "tag": "7.2.4-alpne"}, "redis")
    assert _cont(applied(doc, list(ch.ops)))["image"] == "redis:7.2.4-alpne"


@pytest.mark.parametrize(
    "ref,expected",
    [
        ("redis:7.2.4-alpine", ("redis", "7.2.4-alpine")),
        ("busybox:1.38.0@sha256:abc", ("busybox", "1.38.0")),
        ("localhost:5000/shop/app", ("localhost:5000/shop/app", None)),
        ("localhost:5000/shop/app:v1", ("localhost:5000/shop/app", "v1")),
    ],
)
def test_split_image(ref, expected):
    assert fam.split_image(ref) == expected


def test_image_tag_same_tag_is_rejected():
    with pytest.raises(fam.PlanError):
        _plan("paymentservice", {"mode": "image_tag", "tag": "v0.10.7"})


def test_requests_raise_request_and_limit():
    doc, (ch,) = _plan("checkoutservice", {"mode": "requests", "cpu": "2000"})
    res = _cont(applied(doc, list(ch.ops)))["resources"]
    assert res["requests"]["cpu"] == "2000" and res["limits"]["cpu"] == "2000"
    assert res["requests"]["memory"] == "64Mi"
    assert parse_quantity(res["requests"]["cpu"]) <= parse_quantity(res["limits"]["cpu"])
    assert ch.change_kind == "requests_up"
    assert fam.cause_label({"mode": "requests"}) == "unschedulable_resources"


def test_requests_memory_only():
    doc, (ch,) = _plan("shippingservice", {"mode": "requests", "memory": "12Gi"})
    res = _cont(applied(doc, list(ch.ops)))["resources"]
    assert res["requests"]["memory"] == "12Gi" and res["limits"]["memory"] == "12Gi"
    assert res["requests"]["cpu"] == "100m"


def test_paused_sets_paused_and_changes_template():
    doc, (ch,) = _plan("frontend", {"mode": "paused", "cpu_request": "120m"})
    after = applied(doc, list(ch.ops))
    assert after["spec"]["paused"] is True
    res = _cont(after)["resources"]
    assert res["requests"]["cpu"] == "120m" and res["limits"]["cpu"] == "200m"
    assert after["spec"]["template"] != doc["spec"]["template"]
    assert ch.change_kind == "pause_rollout"
    assert fam.cause_label({"mode": "paused"}) == "rollout_strategy_blocks"


def test_paused_without_template_change_is_rejected():
    with pytest.raises(fam.PlanError):
        _plan("frontend", {"mode": "paused", "cpu_request": "100m"})


# ---------------------------------------------------------------------------- check_params


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"mode": "rollback"},
        {"mode": "image_tag"},
        {"mode": "image_tag", "tag": ""},
        {"mode": "image_tag", "tag": "bad tag"},
        {"mode": "image_tag", "tag": "v1", "cpu": "1"},
        {"mode": "requests"},
        {"mode": "requests", "cpu": "lots"},
        {"mode": "requests", "storage": "1Gi"},
        {"mode": "paused"},
        {"mode": "paused", "cpu_request": "x"},
    ],
)
def test_check_params_rejects_bad_params(params):
    assert fam.check_params(params, (_target("frontend"),))


def test_check_params_rejects_non_deployment():
    t = Target("Service", "boutique", "frontend")
    assert fam.check_params({"mode": "image_tag", "tag": "v1"}, (t,))


@pytest.mark.parametrize(
    "params",
    [
        {"mode": "image_tag", "tag": "v0.10.7-rc1"},
        {"mode": "requests", "cpu": "2000"},
        {"mode": "requests", "cpu": "4", "memory": "12Gi"},
        {"mode": "paused", "cpu_request": "125m"},
    ],
)
def test_check_params_accepts_good_params(params):
    assert fam.check_params(params, (_target("frontend"),)) == []


# ------------------------------------------------------------------------------ messages


def test_messages_do_not_leak():
    assert set(fam.MESSAGES) == {"image_bump", "requests_up", "pause_rollout"}
    for kind, templates in fam.MESSAGES.items():
        assert 3 <= len(templates) <= 6, kind
        for tpl in templates:
            for svc in SERVICES:
                text = tpl.format(svc=svc, tag="v0.10.7-rc1", value="cpu 2000")
                assert find_leaks(text, extra_terms=fam.LABELS) == [], text


# -------------------------------------------------------------------------------- engine


def test_engine_commit_image_tag_round_trip(platform, runs_dir):
    t = _target("paymentservice")
    v = variant(
        family="stuck_rollout",
        targets=[t.to_dict()],
        params={"mode": "image_tag", "tag": "0.10.7"},
        expected_alerts=["ImagePullFailing"],
    )
    baseline = platform.kube.get(t)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _cont(platform.kube.get(t))["image"] == f"{OB}/paymentservice:0.10.7"
    assert len(rec.commits) == 1
    assert find_leaks(rec.commits[0]["message"], extra_terms=fam.LABELS) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(t)["spec"] == baseline["spec"]


def test_engine_drift_paused_round_trip(platform, runs_dir):
    t = _target("frontend")
    v = variant(
        family="stuck_rollout",
        method="drift",
        targets=[t.to_dict()],
        params={"mode": "paused", "cpu_request": "120m"},
        expected_alerts=["DeploymentRolloutStuck"],
    )
    baseline = platform.kube.get(t)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    live = platform.kube.get(t)
    assert live["spec"]["paused"] is True
    assert _cont(live)["resources"]["requests"]["cpu"] == "120m"
    assert rec.commits == () and [c[0] for c in platform.kube.calls] == ["patch"]
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(t)["spec"] == baseline["spec"]


# --------------------------------------------------------------------------- spec files


def _my_spec_files():
    files = sorted(paths.TRAIN_DIR.glob("rollout-*.yaml"))
    if paths.HELDOUT_DIR.exists():
        files += [
            p
            for p in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml"))
            if load_yaml(p).get("family") == "stuck_rollout"
        ]
    return files


def test_spec_files_load_and_match_params():
    files = _my_spec_files()
    assert len([f for f in files if f.parent == paths.TRAIN_DIR]) >= 3
    tree = ManifestTree(FIXTURE_MANIFESTS)
    for path in files:
        v = parse_variant(load_yaml(path), path.name)
        gt_dir = paths.GROUND_TRUTH_DIR if v.split == "train" else path.parent / "ground_truth"
        gt = parse_ground_truth(load_yaml(gt_dir / path.name), path.name)
        (comp,) = v.components
        assert fam.check_params(comp.params, comp.targets) == []
        assert [rc.label for rc in gt.root_causes] == [fam.cause_label(comp.params)]
        assert gt.verify_contract == ("stuck_rollout",)
        assert gt.k8s_af == "loveholidays-gke-ips-2020"
        for t in comp.targets:
            assert any(ch.ops for ch in fam.plan(comp, t, tree.get))


def test_validate_reports_nothing_for_my_variants():
    ids = [p.stem for p in _my_spec_files()]
    problems = validate(manifests=FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(i in p for i in ids)]
    assert mine == []
