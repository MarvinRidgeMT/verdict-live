from __future__ import annotations

import pytest

from faults import paths
from faults.catalog import load_catalog
from faults.engine import clear, inject
from faults.families import latency
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied, parse_quantity
from faults.testing import FIXTURE_MANIFESTS, catalog_with, variant
from faults.validate import check_against_manifests, validate
from faults.vocab import find_leaks

NS = "boutique"
CATALOG = Target("Deployment", NS, "productcatalogservice", "server")
CURRENCY = Target("Deployment", NS, "currencyservice", "server")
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
HELDOUT_IDS = ("hx-583a95", "hx-1b8f15", "hx-e8c3a2")
TRAIN_IDS = ("lat-catalog-delay", "lat-currency-cpu", "lat-frontend-cpu", "lat-catalog-subtle")


def _comp(target: Target, params: dict, method: str = "commit") -> Component:
    return Component(family="latency", method=method, targets=(target,), params=params)


def _server(doc: dict) -> dict:
    return doc["spec"]["template"]["spec"]["containers"][0]


def _env(doc: dict) -> dict:
    return {e["name"]: e.get("value") for e in _server(doc).get("env") or []}


def _lat_variant(**kw):
    base = {"id": "lat-x", "family": "latency", "expected_alerts": ["HighLatencyP95"]}
    return variant(**{**base, **kw})


# ------------------------------------------------------------------------------------ plan


def test_extra_latency_plan_appends_env_var():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [ch] = latency.plan(
        _comp(CATALOG, {"mode": "extra_latency", "value": "400ms"}), CATALOG, tree.get
    )
    assert ch.change_kind == "delay_env" and ch.new_object is None and ch.restart is None
    assert ch.ops == (
        {
            "op": "add",
            "path": "/spec/template/spec/containers/0/env/-",
            "value": {"name": "EXTRA_LATENCY", "value": "400ms"},
        },
    )
    after = applied(tree.get(CATALOG), list(ch.ops))
    assert _env(after) == {"PORT": "3550", "DISABLE_PROFILER": "1", "EXTRA_LATENCY": "400ms"}
    assert ch.context == {"svc": "productcatalogservice", "value": "400ms"}


def test_extra_latency_plan_replaces_existing_value():
    doc = applied(
        ManifestTree(FIXTURE_MANIFESTS).get(CATALOG),
        [
            {
                "op": "add",
                "path": "/spec/template/spec/containers/0/env/-",
                "value": {"name": "EXTRA_LATENCY", "value": "5ms"},
            }
        ],
    )
    [ch] = latency.plan(
        _comp(CATALOG, {"mode": "extra_latency", "value": "1s"}), CATALOG, lambda t: doc
    )
    assert ch.ops == (
        {"op": "replace", "path": "/spec/template/spec/containers/0/env/2/value", "value": "1s"},
    )
    with pytest.raises(PlanError, match="already"):
        latency.plan(
            _comp(CATALOG, {"mode": "extra_latency", "value": "5ms"}), CATALOG, lambda t: doc
        )


def test_extra_latency_plan_creates_env_list_when_missing():
    doc = ManifestTree(FIXTURE_MANIFESTS).get(CATALOG)
    del _server(doc)["env"]
    ops = latency.delay_env_ops(doc, "server", "400ms")
    assert _env(applied(doc, ops)) == {"EXTRA_LATENCY": "400ms"}


def test_cpu_limit_plan_lowers_limit_and_request():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    [ch] = latency.plan(
        _comp(CURRENCY, {"mode": "cpu_limit", "cpu_limit": "30m"}), CURRENCY, tree.get
    )
    assert ch.change_kind == "cpu_down"
    res = _server(applied(tree.get(CURRENCY), list(ch.ops)))["resources"]
    assert res["limits"]["cpu"] == "30m" and res["requests"]["cpu"] == "30m"
    assert parse_quantity(res["requests"]["cpu"]) <= parse_quantity(res["limits"]["cpu"])
    assert res["limits"]["memory"] == "128Mi"  # memory untouched


def test_cpu_limit_plan_refuses_raise():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    with pytest.raises(PlanError, match="not below"):
        latency.plan(
            _comp(CURRENCY, {"mode": "cpu_limit", "cpu_limit": "500m"}), CURRENCY, tree.get
        )


# ---------------------------------------------------------------------------- check_params


@pytest.mark.parametrize(
    "params,targets,needle",
    [
        ({"mode": "extra_latency", "value": "400ms"}, (CURRENCY,), "only read by"),
        ({"mode": "extra_latency", "value": "400"}, (CATALOG,), "Go duration"),
        ({"mode": "extra_latency", "value": "fast"}, (CATALOG,), "Go duration"),
        ({"mode": "extra_latency", "value": "0s"}, (CATALOG,), "positive"),
        ({"mode": "extra_latency"}, (CATALOG,), "Go duration"),
        ({"mode": "extra_latency", "value": "1s", "cpu_limit": "1m"}, (CATALOG,), "unknown params"),
        ({"mode": "cpu_limit", "cpu_limit": "lots"}, (CURRENCY,), "quantity"),
        ({"mode": "cpu_limit", "cpu_limit": "128Mi"}, (CURRENCY,), "CPU quantity"),
        ({"mode": "cpu_limit", "cpu_limit": "0m"}, (CURRENCY,), "positive"),
        ({"mode": "cpu_limit"}, (CURRENCY,), "quantity"),
        ({"mode": "cpu_limit", "cpu_limit": "30m", "value": "1s"}, (CURRENCY,), "unknown params"),
        ({"mode": "sleep", "value": "1s"}, (CATALOG,), "params.mode"),
        ({"value": "1s"}, (CATALOG,), "params.mode"),
        (
            {"mode": "cpu_limit", "cpu_limit": "30m"},
            (Target("Service", NS, "frontend"),),
            "Deployments",
        ),
    ],
)
def test_check_params_rejects(params, targets, needle):
    problems = latency.check_params(params, targets)
    assert any(needle in p for p in problems), problems


@pytest.mark.parametrize(
    "params,targets",
    [
        ({"mode": "extra_latency", "value": "400ms"}, (CATALOG,)),
        ({"mode": "extra_latency", "value": "1m30s"}, (CATALOG,)),
        ({"mode": "cpu_limit", "cpu_limit": "30m"}, (CURRENCY,)),
        ({"mode": "cpu_limit", "cpu_limit": "0.05"}, (CURRENCY,)),
    ],
)
def test_check_params_accepts(params, targets):
    assert latency.check_params(params, targets) == []


def test_cause_label_by_mode():
    assert latency.cause_label({"mode": "extra_latency", "value": "1s"}) == "injected_latency"
    assert latency.cause_label({"mode": "cpu_limit", "cpu_limit": "30m"}) == "cpu_limit_too_low"
    assert set(latency.LABELS) == {"injected_latency", "cpu_limit_too_low"}


# ------------------------------------------------------------------------------ messages


def test_messages_are_clean_for_every_service():
    terms = list(latency.LABELS) + list(TRAIN_IDS) + list(HELDOUT_IDS)
    for kind, templates in latency.MESSAGES.items():
        assert 3 <= len(templates) <= 6, kind
        for tpl in templates:
            for svc in SERVICES:
                for value in ("400ms", "150ms", "1s", "30m", "25m", "20m"):
                    text = tpl.format(svc=svc, value=value)
                    assert find_leaks(text, terms) == [], text


# ---------------------------------------------------------------------- engine round trip


def test_commit_round_trip_extra_latency(platform, runs_dir):
    v = _lat_variant(
        targets=[CATALOG.to_dict()], params={"mode": "extra_latency", "value": "400ms"}
    )
    baseline = platform.kube.get(CATALOG)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _env(platform.kube.get(CATALOG))["EXTRA_LATENCY"] == "400ms"
    assert len(rec.fault_commits()) == 1
    assert find_leaks(rec.commits[0]["message"], latency.LABELS) == []
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(CATALOG)["spec"] == baseline["spec"]


def test_drift_round_trip_cpu_limit(platform, runs_dir):
    v = _lat_variant(
        method="drift",
        targets=[CURRENCY.to_dict()],
        params={"mode": "cpu_limit", "cpu_limit": "30m"},
    )
    baseline = platform.kube.get(CURRENCY)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert rec.commits == () and platform.syncs == []
    res = _server(platform.kube.get(CURRENCY))["resources"]
    assert res["limits"]["cpu"] == "30m" and res["requests"]["cpu"] == "30m"
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(CURRENCY)["spec"] == baseline["spec"]


# ----------------------------------------------------------------------------- spec files


def _spec_paths():
    out = [(paths.TRAIN_DIR / f"{i}.yaml", paths.GROUND_TRUTH_DIR / f"{i}.yaml") for i in TRAIN_IDS]
    out += [
        (paths.HELDOUT_DIR / f"{i}.yaml", paths.HELDOUT_GT_DIR / f"{i}.yaml")
        for i in HELDOUT_IDS
        if (paths.HELDOUT_DIR / f"{i}.yaml").exists()
    ]
    return out


def test_spec_files_load_and_match_params():
    import yaml

    pairs = _spec_paths()
    assert len(pairs) >= len(TRAIN_IDS)
    for spec_path, gt_path in pairs:
        v = parse_variant(yaml.safe_load(spec_path.read_text()), spec_path.name)
        gt = parse_ground_truth(yaml.safe_load(gt_path.read_text()), gt_path.name)
        assert v.family == "latency" and gt.id == v.id
        assert [rc.label for rc in gt.root_causes] == [latency.cause_label(v.components[0].params)]
        assert gt.verify_contract == ("latency",) and gt.k8s_af == "omio-cpu-throttling-2020"
        assert latency.check_params(v.components[0].params, v.components[0].targets) == []


def test_validate_reports_nothing_for_latency_ids():
    ids = TRAIN_IDS + HELDOUT_IDS
    problems = validate(load_catalog(), FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(i in p for i in ids) or "family latency" in p]
    assert mine == []


def test_variants_plan_against_fixture_manifests():
    cat = load_catalog()
    sub = type(cat)(
        causes=cat.causes,
        causes_version=cat.causes_version,
        fix_classes=cat.fix_classes,
        stories=cat.stories,
        variants={k: v for k, v in cat.variants.items() if v.family == "latency"},
        ground_truth={},
    )
    assert check_against_manifests(sub, FIXTURE_MANIFESTS) == []
