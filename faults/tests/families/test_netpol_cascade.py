from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from faults import paths
from faults.catalog import load_catalog
from faults.engine import clear, inject
from faults.families import netpol_cascade as fam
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
REDIS_POLICY = Target("NetworkPolicy", NS, "redis-cart")
REDIS_DEP = Target("Deployment", NS, "redis-cart")
CURRENCY_POLICY = Target("NetworkPolicy", NS, "currencyservice")
CURRENCY_DEP = Target("Deployment", NS, "currencyservice")
REDIS_PARAMS = {
    "pod_selector": {"app": "redis-cart"},
    "allow_from": [{"app": "cart"}],
    "ports": [6379],
}
CURRENCY_PARAMS = {
    "pod_selector": {"app": "currencyservice"},
    "allow_from": [{"app": "checkoutservice"}],
    "ports": [7000],
}

# Upstream network-policies component (kustomize/components/network-policies), cartservice.
UPSTREAM_CART_POLICY = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {"name": "cartservice", "namespace": NS},
    "spec": {
        "podSelector": {"matchLabels": {"app": "cartservice"}},
        "policyTypes": ["Ingress", "Egress"],
        "ingress": [
            {
                "from": [
                    {"podSelector": {"matchLabels": {"app": "frontend"}}},
                    {"podSelector": {"matchLabels": {"app": "checkoutservice"}}},
                ],
                "ports": [{"port": 7070, "protocol": "TCP"}],
            }
        ],
        "egress": [{}],
    },
}


def _component(params, target, method="commit") -> Component:
    return Component(family="netpol_cascade", method=method, targets=(target,), params=params)


def _netpol_variant(**overrides):
    raw = {
        "family": "netpol_cascade",
        "targets": [{"kind": "NetworkPolicy", "namespace": NS, "name": "redis-cart"}],
        "params": REDIS_PARAMS,
        "expected_alerts": ["HighErrorRate"],
    }
    raw.update(overrides)
    return variant(**raw)


# ------------------------------------------------------------------------------------ plan


def test_plan_creates_policy_when_absent():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [ch] = fam.plan(_component(REDIS_PARAMS, REDIS_POLICY), REDIS_POLICY, tree.get)
    assert ch.ops == () and ch.change_kind == "netpol_tighten"
    assert ch.context == {"svc": "redis-cart"}
    assert ch.restart == REDIS_DEP  # guarded pods are rolled to drop old connections
    doc = ch.new_object
    assert doc["apiVersion"] == "networking.k8s.io/v1" and doc["kind"] == "NetworkPolicy"
    assert doc["metadata"] == {"name": "redis-cart", "namespace": NS}  # no labels/annotations
    assert doc["spec"] == {
        "podSelector": {"matchLabels": {"app": "redis-cart"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "cart"}}}],
                "ports": [{"protocol": "TCP", "port": 6379}],
            }
        ],
    }


def test_plan_lists_every_caller_in_one_rule():
    params = {
        "pod_selector": {"app": "productcatalogservice"},
        "allow_from": [
            {"app": "frontend"},
            {"app": "checkoutservice"},
            {"app": "recommendationservice"},
        ],
        "ports": [3555],
    }
    t = Target("NetworkPolicy", NS, "productcatalogservice")
    [ch] = fam.plan(_component(params, t), t, ManifestTree(FIXTURE_MANIFESTS).get)
    [rule] = ch.new_object["spec"]["ingress"]
    assert [f["podSelector"]["matchLabels"]["app"] for f in rule["from"]] == [
        "frontend",
        "checkoutservice",
        "recommendationservice",
    ]
    assert rule["ports"] == [{"protocol": "TCP", "port": 3555}]


def test_plan_replaces_spec_of_existing_upstream_policy():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    target = Target("NetworkPolicy", NS, "cartservice")

    def getdoc(t):
        return copy.deepcopy(UPSTREAM_CART_POLICY) if t == target else tree.get(t)

    params = {
        "pod_selector": {"app": "cartservice"},
        "allow_from": [{"app": "frontend"}],
        "ports": [7070],
    }
    [ch] = fam.plan(_component(params, target), target, getdoc)
    assert ch.new_object is None
    assert [op["path"] for op in ch.ops] == ["/spec"] and ch.ops[0]["op"] == "replace"
    after = applied(UPSTREAM_CART_POLICY, list(ch.ops))
    assert after["metadata"] == UPSTREAM_CART_POLICY["metadata"]
    assert after["spec"]["egress"] == [{}]  # egress untouched
    assert after["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert after["spec"]["ingress"] == [
        {
            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
            "ports": [{"protocol": "TCP", "port": 7070}],
        }
    ]
    assert ch.restart == Target("Deployment", NS, "cartservice")


def test_plan_existing_policy_already_matching_is_a_noop():
    target = Target("NetworkPolicy", NS, "cartservice")
    params = {
        "pod_selector": {"app": "cartservice"},
        "allow_from": [{"app": "frontend"}, {"app": "checkoutservice"}],
        "ports": [7070],
    }
    current = copy.deepcopy(UPSTREAM_CART_POLICY)
    current["spec"]["ingress"][0]["ports"] = [{"protocol": "TCP", "port": 7070}]
    [ch] = fam.plan(
        _component(params, target),
        target,
        lambda t: copy.deepcopy(current) if t == target else None,
    )
    assert ch.ops == () and ch.new_object is None and ch.restart is None


def test_plan_skips_restart_when_no_matching_deployment():
    t = Target("NetworkPolicy", NS, "allow-to-legacy")
    params = {"pod_selector": {"app": "legacy"}, "allow_from": [{"app": "frontend"}], "ports": [80]}
    [ch] = fam.plan(_component(params, t), t, ManifestTree(FIXTURE_MANIFESTS).get)
    assert ch.restart is None and ch.new_object is not None


# ------------------------------------------------------------------------------ check_params


@pytest.mark.parametrize(
    "params,targets,needle",
    [
        (REDIS_PARAMS, (REDIS_DEP,), "NetworkPolicy"),
        (REDIS_PARAMS, (REDIS_POLICY, CURRENCY_POLICY), "exactly one"),
        ({**REDIS_PARAMS, "pod_selector": {}}, (REDIS_POLICY,), "pod_selector"),
        ({**REDIS_PARAMS, "pod_selector": "redis-cart"}, (REDIS_POLICY,), "pod_selector"),
        ({**REDIS_PARAMS, "allow_from": []}, (REDIS_POLICY,), "allow_from"),
        ({**REDIS_PARAMS, "allow_from": ["cartservice"]}, (REDIS_POLICY,), "allow_from"),
        ({**REDIS_PARAMS, "ports": []}, (REDIS_POLICY,), "ports"),
        ({**REDIS_PARAMS, "ports": ["6379"]}, (REDIS_POLICY,), "ports"),
        ({**REDIS_PARAMS, "ports": [70000]}, (REDIS_POLICY,), "ports"),
        ({**REDIS_PARAMS, "ports": [True]}, (REDIS_POLICY,), "ports"),
        ({**REDIS_PARAMS, "egress": []}, (REDIS_POLICY,), "unknown params"),
        ({"allow_from": [{"app": "x"}], "ports": [1]}, (REDIS_POLICY,), "pod_selector"),
    ],
)
def test_check_params_rejects_bad_params(params, targets, needle):
    problems = fam.check_params(params, targets)
    assert any(needle in p for p in problems), problems


def test_check_params_accepts_good_params():
    assert fam.check_params(REDIS_PARAMS, (REDIS_POLICY,)) == []
    assert fam.cause_label(REDIS_PARAMS) == "networkpolicy_blocks_dependency"
    assert fam.cause_label(REDIS_PARAMS) in fam.LABELS


# ---------------------------------------------------------------------------------- engine


def test_commit_creates_policy_then_clear_deletes_it(platform, runs_dir):
    v = _netpol_variant(method="commit")
    baseline_dep = platform.kube.get(REDIS_DEP)
    assert platform.kube.get(REDIS_POLICY) is None
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)

    live = platform.kube.get(REDIS_POLICY)
    assert live is not None
    assert live["spec"]["ingress"][0]["from"] == [{"podSelector": {"matchLabels": {"app": "cart"}}}]
    assert live["metadata"]["annotations"].keys() == {"verdict/commit"}  # only the sync stamp
    dep_tmpl = platform.kube.get(REDIS_DEP)["spec"]["template"]
    assert "kubectl.kubernetes.io/restartedAt" in dep_tmpl["metadata"]["annotations"]
    [entry] = rec.commits
    assert find_leaks(entry["message"], [v.id, "networkpolicy_blocks_dependency"]) == []
    assert "redis-cart" in entry["message"]
    wt = Path(rec.worktree) / paths.MANIFESTS_REL
    assert ManifestTree(wt).get(REDIS_POLICY) is not None  # in Git

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(REDIS_POLICY) is None
    assert platform.kube.get(REDIS_DEP)["spec"] == baseline_dep["spec"]


def test_drift_creates_policy_without_commit_then_clear(platform, runs_dir):
    v = _netpol_variant(
        method="drift",
        params=CURRENCY_PARAMS,
        targets=[{"kind": "NetworkPolicy", "namespace": NS, "name": "currencyservice"}],
    )
    baseline_dep = platform.kube.get(CURRENCY_DEP)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)

    assert rec.commits == () and platform.syncs == []
    assert [c[0] for c in platform.kube.calls] == ["create", "restart"]
    live = platform.kube.get(CURRENCY_POLICY)
    assert live["spec"]["podSelector"] == {"matchLabels": {"app": "currencyservice"}}
    assert live["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 7000}]

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(CURRENCY_POLICY) is None
    assert platform.kube.get(CURRENCY_DEP)["spec"] == baseline_dep["spec"]


def test_drift_replaces_existing_policy_and_clear_restores_it(platform, runs_dir):
    platform.kube.put(UPSTREAM_CART_POLICY)
    target = Target("NetworkPolicy", NS, "cartservice")
    v = _netpol_variant(
        method="drift",
        targets=[{"kind": "NetworkPolicy", "namespace": NS, "name": "cartservice"}],
        params={
            "pod_selector": {"app": "cartservice"},
            "allow_from": [{"app": "frontend"}],
            "ports": [7070],
        },
    )
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert [c[0] for c in platform.kube.calls] == ["patch", "restart"]
    live = platform.kube.get(target)
    assert len(live["spec"]["ingress"][0]["from"]) == 1 and live["spec"]["egress"] == [{}]

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(target)["spec"] == UPSTREAM_CART_POLICY["spec"]


# ---------------------------------------------------------------------------------- leaks


def test_messages_are_clean_for_every_service():
    for templates in fam.MESSAGES.values():
        assert 3 <= len(templates) <= 6
        for template in templates:
            for svc in SERVICES:
                text = template.format(svc=svc)
                assert find_leaks(text, ["networkpolicy_blocks_dependency"]) == [], text


# ---------------------------------------------------------------------------------- specs


def _my_spec_files() -> list[tuple[Path, Path]]:
    out = [
        (p, paths.GROUND_TRUTH_DIR / p.name) for p in sorted(paths.TRAIN_DIR.glob("netpol-*.yaml"))
    ]
    for p in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml")):
        if yaml.safe_load(p.read_text()).get("family") == "netpol_cascade":
            out.append((p, paths.HELDOUT_GT_DIR / p.name))
    return out


def test_spec_files_load_and_plan_against_fixtures():
    files = _my_spec_files()
    assert sum(1 for s, _ in files if s.parent == paths.TRAIN_DIR) >= 3
    tree = ManifestTree(FIXTURE_MANIFESTS)
    for spec_path, gt_path in files:
        v = parse_variant(yaml.safe_load(spec_path.read_text()), str(spec_path))
        gt = parse_ground_truth(yaml.safe_load(gt_path.read_text()), str(gt_path))
        assert v.family == "netpol_cascade" and gt.id == v.id
        assert [rc.label for rc in gt.root_causes] == [fam.cause_label(v.components[0].params)]
        assert gt.verify_contract == ("netpol_cascade",) and gt.k8s_af == "reddit-piday-2023"
        comp = v.components[0]
        assert fam.check_params(comp.params, comp.targets) == []
        [ch] = fam.plan(comp, comp.targets[0], tree.get)
        assert ch.new_object is not None and ch.restart is not None
        fix = next(f for f in gt.acceptable_fixes if f["class"] == "correct_networkpolicy")
        assert fix["target"] == comp.targets[0].ref


def test_validate_reports_nothing_about_my_variants():
    ids = [s.stem for s, _ in _my_spec_files()]
    problems = validate(load_catalog(), FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(i in p for i in ids) or "netpol_cascade" in p]
    assert mine == []
