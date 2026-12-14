from __future__ import annotations

from pathlib import Path

import pytest

from faults import paths
from faults.catalog import load_yaml
from faults.engine import clear, inject
from faults.families import wrong_selector as fam
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied
from faults.testing import FIXTURE_MANIFESTS, catalog_with, variant
from faults.validate import validate
from faults.vocab import find_leaks

NS = "boutique"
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


def svc(name: str) -> Target:
    return Target("Service", NS, name)


def svc_dict(name: str) -> dict[str, str]:
    return {"kind": "Service", "namespace": NS, "name": name}


def comp(
    mode: str,
    selector: dict[str, str],
    *names: str,
    method: str = "commit",
    choose_one: bool = False,
) -> Component:
    return Component(
        family="wrong_selector",
        method=method,
        targets=tuple(svc(n) for n in names),
        params={"mode": mode, "selector": selector},
        choose_one=choose_one,
    )


def sel_variant(**overrides):
    base = {
        "family": "wrong_selector",
        "targets": [svc_dict("productcatalogservice")],
        "params": {"mode": "add", "selector": {"version": "v2"}},
        "expected_alerts": ["ServiceNoEndpoints", "HighErrorRate"],
    }
    base.update(overrides)
    return variant(**base)


def selector(platform, name: str) -> dict[str, str]:
    return platform.kube.get(svc(name))["spec"]["selector"]


def pod_labels(tree_get, name: str) -> dict[str, str]:
    return tree_get(Target("Deployment", NS, name))["spec"]["template"]["metadata"]["labels"]


@pytest.fixture
def tree() -> ManifestTree:
    return ManifestTree(FIXTURE_MANIFESTS)


# ------------------------------------------------------------------------------------ plan


def test_add_mode_appends_key_and_matches_no_pods(tree):
    c = comp("add", {"version": "v2"}, "productcatalogservice")
    [ch] = fam.plan(c, svc("productcatalogservice"), tree.get)
    assert ch.change_kind == "selector_change"
    assert list(ch.ops) == [{"op": "add", "path": "/spec/selector/version", "value": "v2"}]
    after = applied(tree.get(svc("productcatalogservice")), list(ch.ops))
    assert after["spec"]["selector"] == {"app": "productcatalogservice", "version": "v2"}
    labels = pod_labels(tree.get, "productcatalogservice")
    assert not all(labels.get(k) == v for k, v in after["spec"]["selector"].items())
    assert ch.context == {
        "svc": "productcatalogservice",
        "selector": "app=productcatalogservice,version=v2",
    }


def test_set_mode_replaces_selector(tree):
    c = comp("set", {"app": "payment-service"}, "paymentservice")
    [ch] = fam.plan(c, svc("paymentservice"), tree.get)
    assert list(ch.ops) == [
        {"op": "replace", "path": "/spec/selector", "value": {"app": "payment-service"}}
    ]
    after = applied(tree.get(svc("paymentservice")), list(ch.ops))
    assert after["spec"]["selector"] == {"app": "payment-service"}
    assert pod_labels(tree.get, "paymentservice") == {"app": "paymentservice"}


def test_add_mode_with_prefixed_key(tree):
    c = comp("add", {"app.kubernetes.io/name": "emailservice"}, "emailservice")
    [ch] = fam.plan(c, svc("emailservice"), tree.get)
    assert ch.ops[0]["path"] == "/spec/selector/app.kubernetes.io~1name"
    after = applied(tree.get(svc("emailservice")), list(ch.ops))
    assert after["spec"]["selector"]["app.kubernetes.io/name"] == "emailservice"


def test_plan_refuses_selector_that_still_matches_pods():
    service = {
        "kind": "Service",
        "metadata": {"name": "cartservice"},
        "spec": {"selector": {"app": "cartservice"}},
    }
    deployment = {
        "kind": "Deployment",
        "metadata": {"name": "cartservice"},
        "spec": {"template": {"metadata": {"labels": {"app": "cartservice", "tier": "backend"}}}},
    }

    def getdoc(t: Target):
        return service if t.kind == "Service" else deployment

    with pytest.raises(PlanError, match="still matches"):
        fam.plan(comp("add", {"tier": "backend"}, "cartservice"), svc("cartservice"), getdoc)


def test_plan_refuses_missing_service(tree):
    with pytest.raises(PlanError, match="not found"):
        fam.plan(comp("add", {"version": "v2"}, "nosuch"), svc("nosuch"), tree.get)


# ------------------------------------------------------------------------------ check_params


@pytest.mark.parametrize(
    "params,targets,needle",
    [
        (
            {"mode": "add", "selector": {"version": "v2"}},
            (Target("Deployment", NS, "cartservice"),),
            "Services",
        ),
        ({"mode": "replace", "selector": {"version": "v2"}}, (svc("cartservice"),), "mode"),
        ({"mode": "add"}, (svc("cartservice"),), "selector"),
        ({"mode": "add", "selector": {}}, (svc("cartservice"),), "selector"),
        ({"mode": "add", "selector": {"bad key!": "x"}}, (svc("cartservice"),), "label key"),
        ({"mode": "add", "selector": {"version": "v 2"}}, (svc("cartservice"),), "label value"),
        ({"mode": "add", "selector": {"app": "cart"}}, (svc("cartservice"),), "mode set"),
        (
            {"mode": "set", "selector": {"app": "cartservice"}},
            (svc("cartservice"),),
            "still matches",
        ),
        (
            {"mode": "add", "selector": {"version": "v2"}, "extra": 1},
            (svc("cartservice"),),
            "unknown",
        ),
    ],
)
def test_check_params_rejects_bad_params(params, targets, needle):
    problems = fam.check_params(params, targets)
    assert any(needle in p for p in problems), problems


def test_check_params_accepts_good_params():
    assert (
        fam.check_params(
            {"mode": "set", "selector": {"app": "payment-service"}}, (svc("paymentservice"),)
        )
        == []
    )
    assert (
        fam.check_params(
            {"mode": "add", "selector": {"release": "stable"}},
            (svc("checkoutservice"), svc("paymentservice")),
        )
        == []
    )
    assert fam.cause_label({}) == "service_selector_mismatch"
    assert fam.LABELS == ("service_selector_mismatch",)


# ------------------------------------------------------------------------------------ engine


def test_commit_round_trip(platform, runs_dir):
    v = sel_variant()
    baseline = platform.kube.get(svc("productcatalogservice"))
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert selector(platform, "productcatalogservice") == {
        "app": "productcatalogservice",
        "version": "v2",
    }
    assert len(rec.fault_commits()) == 1
    assert find_leaks(rec.commits[0]["message"]) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(svc("productcatalogservice"))["spec"] == baseline["spec"]


def test_drift_round_trip(platform, runs_dir):
    v = sel_variant(
        method="drift",
        targets=[svc_dict("paymentservice")],
        params={"mode": "set", "selector": {"app": "payment-service"}},
    )
    baseline = platform.kube.get(svc("paymentservice"))
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert selector(platform, "paymentservice") == {"app": "payment-service"}
    assert rec.commits == () and platform.syncs == []
    # Pods are untouched: the Deployment still carries app=paymentservice.
    dep = platform.kube.get(Target("Deployment", NS, "paymentservice"))
    assert dep["spec"]["template"]["metadata"]["labels"] == {"app": "paymentservice"}
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(svc("paymentservice"))["spec"] == baseline["spec"]


def test_target_choice_one_picks_a_single_target(platform, runs_dir):
    v = sel_variant(
        method="drift",
        target_choice="one",
        targets=[svc_dict("checkoutservice"), svc_dict("paymentservice")],
        params={"mode": "add", "selector": {"release": "stable"}},
    )
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert len(rec.chosen_targets) == 1
    chosen = rec.chosen_targets[0]["name"]
    other = ({"checkoutservice", "paymentservice"} - {chosen}).pop()
    assert selector(platform, chosen) == {"app": chosen, "release": "stable"}
    assert selector(platform, other) == {"app": other}
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert selector(platform, chosen) == {"app": chosen}


# ------------------------------------------------------------------------------------ leaks


def test_messages_are_leak_free():
    for templates in fam.MESSAGES.values():
        assert 3 <= len(templates) <= 6
        for template in templates:
            for name in SERVICES:
                text = template.format(svc=name, selector=f"app={name},version=v2")
                assert find_leaks(text, extra_terms=fam.LABELS) == [], text


# ------------------------------------------------------------------------------------ specs


def _own_files() -> list[tuple[Path, Path]]:
    specs = sorted(paths.TRAIN_DIR.glob("sel-*.yaml"))
    pairs = [(p, paths.GROUND_TRUTH_DIR / p.name) for p in specs]
    for p in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml")):
        if load_yaml(p).get("family") == "wrong_selector":
            pairs.append((p, paths.HELDOUT_GT_DIR / p.name))
    return pairs


def test_own_spec_files_load_and_plan():
    pairs = _own_files()
    train = [p for p, _ in pairs if p.parent == paths.TRAIN_DIR]
    assert len(train) >= 3
    tree = ManifestTree(FIXTURE_MANIFESTS)
    for spec_path, gt_path in pairs:
        v = parse_variant(load_yaml(spec_path), spec_path.name)
        gt = parse_ground_truth(load_yaml(gt_path), gt_path.name)
        assert v.family == "wrong_selector" and gt.id == v.id
        assert [rc.label for rc in gt.root_causes] == [fam.cause_label(v.components[0].params)]
        assert gt.verify_contract == ("wrong_selector",) and gt.k8s_af == "monzo-endpoints-2017"
        for c in v.components:
            assert fam.check_params(c.params, c.targets) == []
            for t in c.targets:
                assert any(ch.ops for ch in fam.plan(c, t, tree.get))


def test_heldout_targets_are_pre_registered():
    if not paths.HELDOUT_SET.is_default:
        pytest.skip("checks v1's pre-registered targets; another HELDOUT_SET is selected")
    held = {
        load_yaml(p)["targets"][0]["name"] for p, _ in _own_files() if p.parent == paths.HELDOUT_DIR
    }
    if not held:
        pytest.skip("held-out specs are not present on this machine")
    assert {"currencyservice", "shippingservice"} <= held


def test_validate_reports_nothing_for_own_ids():
    ids = [p.stem for p, _ in _own_files()]
    problems = validate(manifests=FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(i in p for i in ids)]
    assert mine == []
