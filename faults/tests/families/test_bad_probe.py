from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from faults import paths
from faults.engine import clear, inject
from faults.families import bad_probe
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import Component, Target, parse_ground_truth, parse_variant
from faults.ops import applied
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
TRAIN_IDS = (
    "probe-cart-ready-port",
    "probe-ads-live-aggressive",
    "probe-front-ready-path",
    "probe-currency-live-port",
)
HELDOUT_IDS = ("hx-bac7dd", "hx-94b89f", "hx-dcbaed")


def _target(name: str, cname: str = "server") -> Target:
    return Target("Deployment", "boutique", name, cname)


def _plan(name: str, probe: str, changes: dict, cname: str = "server"):
    tree = ManifestTree(FIXTURE_MANIFESTS)
    t = _target(name, cname)
    comp = Component("bad_probe", "commit", (t,), {"probe": probe, "set": changes})
    return tree, t, bad_probe.plan(comp, t, tree.get)


def _probe_after(tree, t, changes, probe_key):
    doc = applied(tree.get(t), list(changes[0].ops))
    return next(
        c for c in doc["spec"]["template"]["spec"]["containers"] if c["name"] == t.container
    )[probe_key]


def test_grpc_port_change():
    tree, t, ch = _plan("cartservice", "readiness", {"port": 7000})
    assert ch[0].ops == (
        {
            "op": "replace",
            "value": 7000,
            "path": "/spec/template/spec/containers/0/readinessProbe/grpc/port",
        },
    )
    assert ch[0].change_kind == "probe_port"
    probe = _probe_after(tree, t, ch, "readinessProbe")
    assert probe == {"initialDelaySeconds": 15, "grpc": {"port": 7000}}
    # liveness untouched
    live = _probe_after(tree, t, ch, "livenessProbe")
    assert live["grpc"]["port"] == 7070


def test_http_path_change_keeps_headers():
    tree, t, ch = _plan("frontend", "readiness", {"path": "/healthz"})
    assert ch[0].change_kind == "probe_path"
    probe = _probe_after(tree, t, ch, "readinessProbe")
    assert probe["httpGet"]["path"] == "/healthz" and probe["httpGet"]["port"] == 8080
    assert probe["httpGet"]["httpHeaders"][0]["name"] == "Cookie"


def test_tcp_port_change():
    tree, t, ch = _plan("redis-cart", "liveness", {"port": 6380}, cname="redis")
    assert _probe_after(tree, t, ch, "livenessProbe")["tcpSocket"]["port"] == 6380


def test_timing_fields_created_and_replaced():
    tree, t, ch = _plan(
        "adservice",
        "liveness",
        {"initialDelaySeconds": 0, "timeoutSeconds": 1, "periodSeconds": 2, "failureThreshold": 1},
    )
    assert ch[0].change_kind == "probe_timing"
    ops = {o["path"].rsplit("/", 1)[1]: o["op"] for o in ch[0].ops}
    assert ops == {
        "initialDelaySeconds": "replace",
        "periodSeconds": "replace",
        "timeoutSeconds": "add",
        "failureThreshold": "add",
    }
    probe = _probe_after(tree, t, ch, "livenessProbe")
    assert probe == {
        "initialDelaySeconds": 0,
        "periodSeconds": 2,
        "timeoutSeconds": 1,
        "failureThreshold": 1,
        "grpc": {"port": 9555},
    }


def test_unchanged_value_yields_no_op():
    _, _, ch = _plan("cartservice", "readiness", {"port": 7070})
    assert ch[0].ops == ()


def test_path_on_grpc_probe_is_rejected():
    with pytest.raises(PlanError, match="not an httpGet"):
        _plan("cartservice", "readiness", {"path": "/healthz"})


def test_missing_probe_is_rejected():
    tree = ManifestTree(FIXTURE_MANIFESTS)
    t = _target("cartservice")
    doc = tree.get(t)
    del doc["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]
    comp = Component("bad_probe", "drift", (t,), {"probe": "liveness", "set": {"port": 1}})
    with pytest.raises(PlanError, match="no livenessProbe"):
        bad_probe.plan(comp, t, lambda _t: doc)


@pytest.mark.parametrize(
    "params,needle",
    [
        ({"probe": "startup", "set": {"port": 1}}, "params.probe"),
        ({"probe": "readiness"}, "params.set"),
        ({"probe": "readiness", "set": {}}, "params.set"),
        ({"probe": "readiness", "set": {"port": "7070"}}, "port"),
        ({"probe": "readiness", "set": {"port": 70000}}, "port"),
        ({"probe": "readiness", "set": {"port": True}}, "port"),
        ({"probe": "readiness", "set": {"path": "healthz"}}, "path"),
        ({"probe": "readiness", "set": {"timeoutSeconds": 0}}, "timeoutSeconds"),
        ({"probe": "readiness", "set": {"initialDelaySeconds": -1}}, "initialDelaySeconds"),
        ({"probe": "readiness", "set": {"successThreshold": 2}}, "unknown params.set"),
        ({"probe": "readiness", "set": {"port": 1}, "extra": 1}, "unknown params"),
    ],
)
def test_check_params_rejects(params, needle):
    problems = bad_probe.check_params(params, (_target("cartservice"),))
    assert any(needle in p for p in problems), problems


def test_check_params_rejects_bad_targets():
    ok = {"probe": "liveness", "set": {"port": 1}}
    assert bad_probe.check_params(ok, (_target("cartservice"),)) == []
    assert bad_probe.check_params(ok, (Target("Service", "boutique", "cartservice"),))
    assert bad_probe.check_params(ok, (Target("Deployment", "boutique", "cartservice"),))


def test_messages_are_clean():
    for kind, templates in bad_probe.MESSAGES.items():
        assert 3 <= len(templates) <= 6, kind
        for tpl in templates:
            for svc in SERVICES:
                text = tpl.format(svc=svc, probe="readiness", port="7000", path="/healthz")
                assert find_leaks(text, bad_probe.LABELS) == [], text


def _cart_probe(platform) -> dict:
    return platform.kube.get(_target("cartservice"))["spec"]["template"]["spec"]["containers"][0][
        "readinessProbe"
    ]


@pytest.mark.parametrize("method", ["commit", "drift"])
def test_engine_round_trip(platform, runs_dir, method):
    v = variant(
        family="bad_probe",
        method=method,
        params={"probe": "readiness", "set": {"port": 7000, "periodSeconds": 3}},
        expected_alerts=["PodNotReady"],
    )
    baseline = platform.kube.get(_target("cartservice"))
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    probe = _cart_probe(platform)
    assert probe["grpc"]["port"] == 7000 and probe["periodSeconds"] == 3
    if method == "commit":
        assert len(rec.commits) == 1
        assert find_leaks(rec.commits[0]["message"], bad_probe.LABELS) == []
    else:
        assert rec.commits == ()
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(_target("cartservice"))["spec"] == baseline["spec"]


def _spec_files() -> list[tuple[str, Path, Path]]:
    out = [
        (
            vid,
            paths.FAULTS_DIR / "suite" / "train" / f"{vid}.yaml",
            paths.GROUND_TRUTH_DIR / f"{vid}.yaml",
        )
        for vid in TRAIN_IDS
    ]
    if paths.HELDOUT_DIR.exists():
        out += [
            (vid, paths.HELDOUT_DIR / f"{vid}.yaml", paths.HELDOUT_GT_DIR / f"{vid}.yaml")
            for vid in HELDOUT_IDS
            if (paths.HELDOUT_DIR / f"{vid}.yaml").exists()
        ]
    return out


@pytest.mark.parametrize("vid,spec,truth", _spec_files())
def test_spec_files_load_and_plan(vid, spec, truth):
    v = parse_variant(yaml.safe_load(spec.read_text()), str(spec))
    gt = parse_ground_truth(yaml.safe_load(truth.read_text()), str(truth))
    assert v.id == gt.id == vid and v.family == "bad_probe"
    comp = v.components[0]
    assert bad_probe.check_params(comp.params, comp.targets) == []
    assert [rc.label for rc in gt.root_causes] == [bad_probe.cause_label(comp.params)]
    tree = ManifestTree(FIXTURE_MANIFESTS)
    assert bad_probe.plan(comp, comp.targets[0], tree.get)[0].ops


def test_heldout_targets_are_preregistered_services():
    if not all((paths.HELDOUT_DIR / f"{vid}.yaml").exists() for vid in HELDOUT_IDS):
        pytest.skip("held-out files are private and not present")
    names = {
        yaml.safe_load((paths.HELDOUT_DIR / f"{vid}.yaml").read_text())["targets"][0]["name"]
        for vid in HELDOUT_IDS
    }
    assert {"productcatalogservice", "shippingservice"} <= names


def test_validate_has_no_problem_for_these_variants():
    ids = TRAIN_IDS + HELDOUT_IDS
    problems = validate(manifests=FIXTURE_MANIFESTS)
    mine = [p for p in problems if any(vid in p for vid in ids)]
    assert mine == []
