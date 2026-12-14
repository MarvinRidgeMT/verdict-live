from __future__ import annotations

from pathlib import Path

import pytest

from faults import paths
from faults.catalog import load_catalog, load_yaml
from faults.engine import clear, inject
from faults.families import crashloop_env as fam
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied
from faults.testing import FIXTURE_MANIFESTS, catalog_with, variant
from faults.validate import validate
from faults.vocab import find_leaks

FRONTEND = Target("Deployment", "boutique", "frontend", "server")
CHECKOUT = Target("Deployment", "boutique", "checkoutservice", "server")
ADS = Target("Deployment", "boutique", "adservice", "server")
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
TRAIN_IDS = (
    "env-frontend-checkout-addr",
    "env-checkout-payment-addr",
    "env-recs-catalog-name",
    "env-frontend-cart-port",
)


def _comp(target: Target, **params) -> Component:
    return Component(family="crashloop_env", method="commit", targets=(target,), params=params)


def _env(doc: dict) -> dict[str, dict]:
    cont = doc["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in cont.get("env") or []}


def _plan_and_apply(target: Target, **params) -> tuple[list, dict, dict]:
    tree = ManifestTree(FIXTURE_MANIFESTS)
    before = tree.get(target)
    changes = fam.plan(_comp(target, **params), target, tree.get)
    after = applied(before, list(changes[0].ops))
    return changes, _env(before), _env(after)


# ------------------------------------------------------------------------------- plan per mode


def test_remove_deletes_only_that_entry():
    changes, before, after = _plan_and_apply(FRONTEND, mode="remove", env="CHECKOUT_SERVICE_ADDR")
    assert changes[0].change_kind == "env_remove"
    assert changes[0].ops[0]["op"] == "remove"
    assert "CHECKOUT_SERVICE_ADDR" not in after
    assert set(before) - set(after) == {"CHECKOUT_SERVICE_ADDR"}
    assert changes[0].context["dep"] == "checkoutservice"


def test_rename_keeps_value_under_new_name():
    changes, before, after = _plan_and_apply(
        CHECKOUT, mode="rename", env="SHIPPING_SERVICE_ADDR", new_name="SHIPPING_SVC_ADDR"
    )
    assert changes[0].change_kind == "env_rename"
    assert "SHIPPING_SERVICE_ADDR" not in after
    kept = {k: v for k, v in after["SHIPPING_SVC_ADDR"].items() if k != "name"}
    assert kept == {k: v for k, v in before["SHIPPING_SERVICE_ADDR"].items() if k != "name"}
    assert "valueFrom" in kept  # the fixture backs it with a ConfigMap, like platform/manifests
    assert len(after) == len(before)


def test_set_replaces_value_and_kind_depends_on_name():
    changes, _, after = _plan_and_apply(
        FRONTEND, mode="set", env="CART_SERVICE_ADDR", value="cartservice:7000"
    )
    assert changes[0].change_kind == "env_addr_set"
    assert after["CART_SERVICE_ADDR"] == {"name": "CART_SERVICE_ADDR", "value": "cartservice:7000"}

    changes, _, after = _plan_and_apply(ADS, mode="set", env="PORT", value="9555/TCP")
    assert changes[0].change_kind == "env_value_set"
    assert after["PORT"]["value"] == "9555/TCP"


def test_set_drops_value_from():
    _, before, after = _plan_and_apply(
        FRONTEND, mode="set", env="CURRENCY_SERVICE_ADDR", value="currencyservice:7001"
    )
    assert "valueFrom" in before["CURRENCY_SERVICE_ADDR"]
    assert after["CURRENCY_SERVICE_ADDR"] == {
        "name": "CURRENCY_SERVICE_ADDR",
        "value": "currencyservice:7001",
    }


@pytest.mark.parametrize(
    "params",
    [
        {"mode": "remove", "env": "NOT_THERE"},
        {"mode": "rename", "env": "PORT", "new_name": "CART_SERVICE_ADDR"},  # new name already set
        {"mode": "set", "env": "PORT", "value": "8080"},  # no-op
    ],
)
def test_plan_refuses_missing_or_noop(params):
    tree = ManifestTree(FIXTURE_MANIFESTS)
    with pytest.raises(PlanError):
        fam.plan(_comp(FRONTEND, **params), FRONTEND, tree.get)


def test_cause_label():
    assert fam.cause_label({"mode": "remove"}) == "missing_env_var"
    assert fam.cause_label({"mode": "rename"}) == "missing_env_var"
    assert fam.cause_label({"mode": "set"}) == "wrong_env_value"
    assert set(fam.LABELS) == {"missing_env_var", "wrong_env_value"}


def test_dependency_name():
    assert fam.dependency_name("PRODUCT_CATALOG_SERVICE_ADDR") == "productcatalogservice"
    assert fam.dependency_name("REDIS_ADDR") == "redis"
    assert fam.dependency_name("PORT") == "port"


# ------------------------------------------------------------------------------- check_params


def test_check_params_accepts_good():
    t = (FRONTEND,)
    assert fam.check_params({"mode": "remove", "env": "CART_SERVICE_ADDR"}, t) == []
    assert fam.check_params({"mode": "rename", "env": "A_ADDR", "new_name": "B_ADDR"}, t) == []
    assert fam.check_params({"mode": "set", "env": "PORT", "value": "9555/TCP"}, t) == []


@pytest.mark.parametrize(
    "params,targets",
    [
        ({"mode": "delete", "env": "PORT"}, (FRONTEND,)),
        ({"mode": "remove"}, (FRONTEND,)),
        ({"mode": "remove", "env": "bad name"}, (FRONTEND,)),
        ({"mode": "remove", "env": "PORT", "value": "1"}, (FRONTEND,)),
        ({"mode": "rename", "env": "PORT"}, (FRONTEND,)),
        ({"mode": "rename", "env": "PORT", "new_name": "PORT"}, (FRONTEND,)),
        ({"mode": "set", "env": "PORT"}, (FRONTEND,)),
        ({"mode": "set", "env": "PORT", "value": 9555}, (FRONTEND,)),
        ({"mode": "remove", "env": "PORT"}, (Target("Service", "boutique", "frontend"),)),
        ({"mode": "remove", "env": "PORT"}, (Target("Deployment", "boutique", "frontend"),)),
    ],
)
def test_check_params_rejects_bad(params, targets):
    assert fam.check_params(params, targets) != []


# ------------------------------------------------------------------------------- engine round trip


def test_commit_round_trip(platform, runs_dir):
    v = variant(
        family="crashloop_env",
        targets=[FRONTEND.to_dict()],
        params={"mode": "remove", "env": "CHECKOUT_SERVICE_ADDR"},
        expected_alerts=["PodCrashLooping"],
    )
    baseline = platform.kube.get(FRONTEND)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert "CHECKOUT_SERVICE_ADDR" not in _env(platform.kube.get(FRONTEND))
    assert len(rec.fault_commits()) == 1
    assert find_leaks(rec.commits[0]["message"]) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(FRONTEND)["spec"] == baseline["spec"]


def test_drift_round_trip(platform, runs_dir):
    v = variant(
        family="crashloop_env",
        method="drift",
        targets=[ADS.to_dict()],
        params={"mode": "set", "env": "PORT", "value": "9555/TCP"},
        expected_alerts=["PodCrashLooping"],
    )
    baseline = platform.kube.get(ADS)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _env(platform.kube.get(ADS))["PORT"]["value"] == "9555/TCP"
    assert rec.commits == ()
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(ADS)["spec"] == baseline["spec"]


# ------------------------------------------------------------------------------- messages


def test_messages_are_clean_for_every_service():
    forbidden = list(fam.LABELS)
    for kind, templates in fam.MESSAGES.items():
        assert 3 <= len(templates) <= 6, kind
        for template in templates:
            for svc in SERVICES:
                text = template.format(
                    svc=svc,
                    env="CART_SERVICE_ADDR",
                    dep="cartservice",
                    value="cartservice:7000",
                    new_name="CART_SVC_ADDR",
                )
                assert find_leaks(text, forbidden) == [], text


# ------------------------------------------------------------------------------- spec files


def _my_spec_files() -> list[tuple[Path, Path]]:
    pairs = [
        (paths.TRAIN_DIR / f"{vid}.yaml", paths.GROUND_TRUTH_DIR / f"{vid}.yaml")
        for vid in TRAIN_IDS
    ]
    for spec in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml")):
        if load_yaml(spec).get("family") == "crashloop_env":
            pairs.append((spec, paths.HELDOUT_GT_DIR / spec.name))
    return pairs


def test_spec_files_load_and_match_labels():
    pairs = _my_spec_files()
    assert len(pairs) >= len(TRAIN_IDS)
    tree = ManifestTree(FIXTURE_MANIFESTS)
    for spec_path, gt_path in pairs:
        v = parse_variant(load_yaml(spec_path), spec_path.name)
        gt = parse_ground_truth(load_yaml(gt_path), gt_path.name)
        assert v.family == "crashloop_env" and gt.id == v.id
        comp = v.components[0]
        assert fam.check_params(comp.params, comp.targets) == []
        assert [rc.label for rc in gt.root_causes] == [fam.cause_label(comp.params)]
        assert gt.k8s_af == "none-crashloop-env" and gt.verify_contract == ("crashloop_env",)
        for t in comp.targets:
            assert fam.plan(comp, t, tree.get)[0].ops


def test_validate_reports_nothing_for_my_variants():
    cat = load_catalog()
    mine = {v.id for v in cat.variants.values() if v.family == "crashloop_env"}
    assert set(TRAIN_IDS) <= mine
    problems = validate(cat, FIXTURE_MANIFESTS)
    assert [p for p in problems if any(vid in p for vid in mine)] == []
