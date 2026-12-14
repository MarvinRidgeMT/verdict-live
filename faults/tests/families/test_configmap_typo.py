from __future__ import annotations

from pathlib import Path

import pytest

from faults import paths
from faults.catalog import load_yaml
from faults.engine import RESTART_ANNOTATION, clear, inject
from faults.families import configmap_typo as fam
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.testing import FIXTURE_MANIFESTS, catalog_with, git_log, variant
from faults.validate import validate
from faults.vocab import find_leaks

CART = Target("Deployment", "boutique", "cartservice", "server")
FRONTEND = Target("Deployment", "boutique", "frontend", "server")
CART_CM = Target("ConfigMap", "boutique", "cartservice-config")
FRONTEND_CM = Target("ConfigMap", "boutique", "frontend-config")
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


def _component(target: Target, env: str, value: str, method: str = "commit") -> Component:
    return Component(
        family="configmap_typo",
        method=method,
        targets=(target,),
        params={"env": env, "value": value},
    )


def _tree() -> ManifestTree:
    return ManifestTree(FIXTURE_MANIFESTS)


def _cm_variant(**overrides):
    raw = {
        "family": "configmap_typo",
        "params": {"env": "REDIS_ADDR", "value": "redis-cart:6380"},
        "expected_alerts": ["HighErrorRate"],
    }
    raw.update(overrides)
    return variant(**raw)


def _template_annotations(doc: dict) -> dict:
    return (doc["spec"]["template"].get("metadata") or {}).get("annotations") or {}


# ------------------------------------------------------------------------------------ plan


@pytest.mark.parametrize(
    "target,env,value,cm,kind",
    [
        (CART, "REDIS_ADDR", "redis-cart:6380", CART_CM, "cm_port"),
        (CART, "REDIS_ADDR", "rediscart:6379", CART_CM, "cm_value"),
        (CART, "REDIS_ADDR", "redis-cart.storefront:6379", CART_CM, "cm_fqdn"),
        (FRONTEND, "CURRENCY_SERVICE_ADDR", "currencyservice:7070", FRONTEND_CM, "cm_port"),
        (
            FRONTEND,
            "PRODUCT_CATALOG_SERVICE_ADDR",
            "productcatalogservice:3505",
            FRONTEND_CM,
            "cm_port",
        ),
    ],
)
def test_plan_edits_configmap_and_restarts_deployment(target, env, value, cm, kind):
    changes = fam.plan(_component(target, env, value), target, _tree().get)
    assert len(changes) == 1
    ch = changes[0]
    assert ch.target == cm
    assert ch.ops == ({"op": "replace", "path": f"/data/{env}", "value": value},)
    assert ch.restart == Target("Deployment", "boutique", target.name)
    assert ch.new_object is None
    assert ch.change_kind == kind
    assert ch.change_kind in fam.MESSAGES
    assert ch.context["svc"] == target.name


def test_plan_names_the_dependency():
    ctx = lambda t, e, v: fam.plan(_component(t, e, v), t, _tree().get)[0].context["dep"]  # noqa: E731
    assert ctx(CART, "REDIS_ADDR", "x:1") == "redis"
    assert ctx(FRONTEND, "CURRENCY_SERVICE_ADDR", "x:1") == "currencyservice"
    assert ctx(FRONTEND, "PRODUCT_CATALOG_SERVICE_ADDR", "x:1") == "productcatalogservice"


def test_plan_rejects_env_with_plain_value(tmp_path):
    # The fixture backs every address with a ConfigMap (like platform/manifests), so make one plain.
    import shutil

    plain = tmp_path / "m"
    shutil.copytree(FIXTURE_MANIFESTS, plain)
    f = plain / "boutique" / "frontend.yaml"
    f.write_text(
        f.read_text().replace(
            "        - name: CART_SERVICE_ADDR\n          valueFrom:\n"
            "            configMapKeyRef:\n"
            "              name: frontend-config\n              key: CART_SERVICE_ADDR",
            "        - name: CART_SERVICE_ADDR\n          value: cartservice:7070",
        )
    )
    assert "- name: CART_SERVICE_ADDR\n          value: cartservice:7070" in f.read_text()
    tree = ManifestTree(plain)
    with pytest.raises(PlanError, match="env CART_SERVICE_ADDR is not backed by a ConfigMap"):
        fam.plan(_component(FRONTEND, "CART_SERVICE_ADDR", "cartservice:7071"), FRONTEND, tree.get)


def test_plan_rejects_missing_env_and_no_op():
    with pytest.raises(PlanError, match="not found"):
        fam.plan(_component(CART, "NOPE_ADDR", "x:1"), CART, _tree().get)
    with pytest.raises(PlanError, match="already"):
        fam.plan(_component(CART, "REDIS_ADDR", "redis-cart:6379"), CART, _tree().get)


def test_plan_escapes_key_in_pointer():
    cm = {
        "kind": "ConfigMap",
        "metadata": {"name": "c", "namespace": "boutique"},
        "data": {"a/b~c": "old:1"},
    }
    dep = {
        "kind": "Deployment",
        "metadata": {"name": "d", "namespace": "boutique"},
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "env": [
                                {
                                    "name": "X",
                                    "valueFrom": {"configMapKeyRef": {"name": "c", "key": "a/b~c"}},
                                }
                            ],
                        }
                    ]
                }
            }
        },
    }
    docs = {"ConfigMap": cm, "Deployment": dep}
    t = Target("Deployment", "boutique", "d", "server")
    ch = fam.plan(_component(t, "X", "new:2"), t, lambda tgt: docs.get(tgt.kind))[0]
    assert ch.ops[0]["path"] == "/data/a~1b~0c"


# ------------------------------------------------------------------------------------ params


def test_check_params_accepts_good_params():
    assert fam.check_params({"env": "REDIS_ADDR", "value": "redis-cart:6380"}, (CART,)) == []


@pytest.mark.parametrize(
    "params,targets",
    [
        ({"env": "REDIS_ADDR"}, (CART,)),
        ({"value": "x:1"}, (CART,)),
        ({"env": "REDIS ADDR", "value": "x:1"}, (CART,)),
        ({"env": "REDIS_ADDR", "value": ""}, (CART,)),
        ({"env": "REDIS_ADDR", "value": "a b"}, (CART,)),
        ({"env": "REDIS_ADDR", "value": 6379}, (CART,)),
        ({"env": "REDIS_ADDR", "value": "x:1", "key": "REDIS_ADDR"}, (CART,)),
        ({"env": "REDIS_ADDR", "value": "x:1"}, (CART_CM,)),
    ],
)
def test_check_params_rejects_bad_params(params, targets):
    assert fam.check_params(params, targets) != []


def test_cause_label():
    assert fam.cause_label({}) == "configmap_value_wrong"
    assert fam.LABELS == ("configmap_value_wrong",)


# ------------------------------------------------------------------------------------ messages


def test_messages_are_clean_for_every_service():
    deps = ("redis", "currencyservice", "productcatalogservice")
    for kind, templates in fam.MESSAGES.items():
        assert 3 <= len(templates) <= 6, kind
        for tpl in templates:
            for svc in SERVICES:
                for dep in deps:
                    text = tpl.format(svc=svc, dep=dep, key="REDIS_ADDR", value="redis-cart:6380")
                    assert find_leaks(text, ("configmap_value_wrong",)) == [], text


# ------------------------------------------------------------------------------------ engine


def test_commit_round_trip_edits_only_the_configmap(platform, runs_dir):
    """P1's sync stamps a config hash on consumers, so the commit needs no restart stamp."""
    v = _cm_variant(method="commit")
    baseline_cm = platform.kube.get(CART_CM)
    baseline_dep = platform.kube.get(CART)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)

    assert platform.kube.get(CART_CM)["data"]["REDIS_ADDR"] == "redis-cart:6380"
    assert RESTART_ANNOTATION not in _template_annotations(platform.kube.get(CART))
    log = git_log(platform.repo, rec.branch)
    assert len(log) == 2 and log[0]["sha"] == rec.fault_commits()[0]
    changed = platform.git.run("show", "--name-only", "--format=", rec.fault_commits()[0])
    assert changed.split() == ["platform/manifests/boutique/cartservice.yaml"]
    diff = platform.git.run("show", "--format=", rec.fault_commits()[0])
    assert "redis-cart:6380" in diff and RESTART_ANNOTATION not in diff
    assert find_leaks(rec.commits[0]["message"], ("configmap_value_wrong",)) == []
    assert not any(c[0] == "restart" for c in platform.kube.calls)

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(CART_CM)["data"] == baseline_cm["data"]
    assert platform.kube.get(CART)["spec"] == baseline_dep["spec"]


def test_drift_round_trip_patches_configmap_and_restarts(platform, runs_dir):
    v = _cm_variant(method="drift", params={"env": "REDIS_ADDR", "value": "rediscart:6379"})
    baseline_cm = platform.kube.get(CART_CM)
    baseline_dep = platform.kube.get(CART)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)

    assert rec.commits == () and platform.syncs == []
    assert platform.kube.get(CART_CM)["data"]["REDIS_ADDR"] == "rediscart:6379"
    calls = [(c[0], c[1][0] if c[0] == "patch" else c[1]) for c in platform.kube.calls]
    assert calls == [("patch", CART_CM.ref), ("restart", "Deployment/boutique/cartservice")]
    assert RESTART_ANNOTATION in _template_annotations(platform.kube.get(CART))
    assert {"ConfigMap", "Deployment"} <= {s["target"]["kind"] for s in rec.snapshots}

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(CART_CM)["data"] == baseline_cm["data"]
    assert platform.kube.get(CART)["spec"] == baseline_dep["spec"]


# ------------------------------------------------------------------------------------ specs


def _own_spec_files() -> list[tuple[Path, Path]]:
    specs = sorted(paths.TRAIN_DIR.glob("cm-*.yaml"))
    pairs = [(p, paths.GROUND_TRUTH_DIR / p.name) for p in specs]
    for p in sorted(paths.HELDOUT_DIR.glob("hx-*.yaml")):
        if load_yaml(p).get("family") == "configmap_typo":
            pairs.append((p, paths.HELDOUT_GT_DIR / p.name))
    return pairs


def test_own_specs_load_and_plan_against_fixtures():
    pairs = _own_spec_files()
    assert len([p for p, _ in pairs if p.parent == paths.TRAIN_DIR]) >= 4
    for spec_path, gt_path in pairs:
        v = parse_variant(load_yaml(spec_path), spec_path.name)
        gt = parse_ground_truth(load_yaml(gt_path), gt_path.name)
        assert v.family == "configmap_typo" and gt.id == v.id
        assert gt.needs_restart is True
        for comp in v.components:
            assert fam.check_params(comp.params, comp.targets) == []
            for t in comp.targets:
                ch = fam.plan(comp, t, _tree().get)[0]
                assert gt.root_causes[0].resource == ch.target.ref
                fix = next(
                    f for f in gt.acceptable_fixes if f["class"] == "correct_configmap_value"
                )
                assert fix["target"] == ch.target.ref
                assert fix["requires_restart_of"] == ch.restart.ref
                baseline = _tree().get(ch.target)["data"][fix["key"]]
                assert fix["value"] == baseline


def test_validate_reports_nothing_for_own_variants():
    ids = [p.stem for p, _ in _own_spec_files()]
    problems = validate(manifests=FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(i in p for i in ids)]
    assert mine == []
