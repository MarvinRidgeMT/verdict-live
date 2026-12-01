"""Shadow rendering: the copy lives in verdict-shadow, no production Service selects it, it
talks to real dependencies by FQDN, and stateful dependencies get throwaway stand-ins."""

from __future__ import annotations

import copy
import json

import pytest

from verify.shadow.manifests import ObjKey, apply_patch, parse_objects, read_tree
from verify.shadow.render import (
    COPY_LABEL,
    SHADOW_NAMESPACE,
    ShadowRenderError,
    clamp_requests,
    parse_quantity,
    render_shadow,
    selects,
)
from verify.shadow.scope import decide

B = "platform/manifests/boutique/"
CART = B + "cartservice.yaml"
FRONTEND = B + "frontend.yaml"
CATALOG = B + "productcatalogservice.yaml"
FT_ID = "copy-0123456789ab"
FAULT_WORDS = ("fault", "inject", "chaos", "ground", "heldout", "test", "oom", "break")


@pytest.fixture
def render_for(git_repo, diff_of):
    """render_for(edits, contract) -> (bundle, before_objects, after_objects)."""

    def run(edits, contract="oom"):
        files = read_tree(git_repo)
        before = parse_objects(files)
        after = parse_objects(apply_patch(files, diff_of(edits)))
        decision = decide(before, after, contract)
        assert decision.testable, decision.reason
        bundle = render_shadow(
            target_after=after[decision.target],
            target_before=before[decision.target],
            configmaps_after={k: after[k] for k in decision.configmaps},
            all_after=after,
            fixtest_id=FT_ID,
        )
        return bundle, before, after

    return run


def _by_kind(bundle, kind, name):
    matches = [o for o in bundle.objects if o["kind"] == kind and o["metadata"]["name"] == name]
    assert len(matches) == 1, [(o["kind"], o["metadata"]["name"]) for o in bundle.objects]
    return matches[0]


def _container(dep, name="server"):
    return next(c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == name)


def _env(container):
    return {e["name"]: e for e in container.get("env", [])}


def test_deployment_is_renamed_into_the_shadow_namespace_with_one_replica(render_for):
    bundle, _, _ = render_for({CATALOG: ("memory: 128Mi", "memory: 256Mi")})
    dep = _by_kind(bundle, "Deployment", "productcatalogservice-shadow")
    assert dep["metadata"]["namespace"] == SHADOW_NAMESPACE
    assert dep["spec"]["replicas"] == 1
    assert all(o["metadata"]["namespace"] == SHADOW_NAMESPACE for o in bundle.objects)


def test_labels_are_replaced_on_metadata_selector_and_template(render_for):
    bundle, _, _ = render_for({CATALOG: ("memory: 128Mi", "memory: 256Mi")})
    dep = _by_kind(bundle, "Deployment", "productcatalogservice-shadow")
    expected = {"app": "productcatalogservice-shadow", COPY_LABEL: FT_ID}
    assert dep["metadata"]["labels"] == expected
    assert dep["spec"]["selector"]["matchLabels"] == expected
    assert dep["spec"]["template"]["metadata"]["labels"] == expected
    assert all(o["metadata"]["labels"][COPY_LABEL] == FT_ID for o in bundle.objects)


def test_no_production_service_selects_any_shadow_pod(render_for):
    bundle, _, after = render_for({CART: ("memory: 128Mi", "memory: 256Mi")})
    services = [o for k, o in after.items() if k.kind == "Service"]
    assert services
    for dep in (o for o in bundle.objects if o["kind"] == "Deployment"):
        pod_labels = dep["spec"]["template"]["metadata"]["labels"]
        for svc in services:
            assert not selects(svc, pod_labels, SHADOW_NAMESPACE)
            # Even if it lived in boutique, the changed labels would not match.
            assert not selects(svc, pod_labels, "boutique")


def test_selects_matches_only_same_namespace_and_subset():
    svc = {"metadata": {"namespace": "boutique"}, "spec": {"selector": {"app": "x"}}}
    assert selects(svc, {"app": "x", "extra": "y"}, "boutique")
    assert not selects(svc, {"app": "x"}, SHADOW_NAMESPACE)
    assert not selects(svc, {"app": "y"}, "boutique")
    assert not selects({"metadata": {}, "spec": {}}, {"app": "x"}, "boutique")


def test_patch_is_applied_and_image_and_env_names_kept(render_for):
    bundle, _, after = render_for({CATALOG: ("memory: 128Mi", "memory: 256Mi")})
    dep = _by_kind(bundle, "Deployment", "productcatalogservice-shadow")
    original = _container(after[ObjKey("Deployment", "boutique", "productcatalogservice")])
    shadow = _container(dep)
    assert shadow["resources"]["limits"]["memory"] == "256Mi"
    assert shadow["image"] == original["image"]
    assert list(_env(shadow)) == list(_env(original))
    assert shadow["readinessProbe"] == original["readinessProbe"]


def test_service_addresses_are_fully_qualified_and_dotted_ones_untouched(render_for):
    bundle, _, _ = render_for({FRONTEND: ("cpu: 200m", "cpu: 300m")}, "latency")
    env = _env(_container(_by_kind(bundle, "Deployment", "frontend-shadow")))
    assert env["CART_SERVICE_ADDR"]["value"] == "cartservice.boutique.svc.cluster.local:7070"
    assert env["COLLECTOR_SERVICE_ADDR"]["value"] == "otel-collector.monitoring:4317"
    assert env["PORT"]["value"] == "8080"


def test_configmaps_are_copied_with_refs_rewritten_and_values_qualified(render_for):
    bundle, _, _ = render_for({FRONTEND: ("cpu: 200m", "cpu: 300m")}, "latency")
    container = _container(_by_kind(bundle, "Deployment", "frontend-shadow"))
    assert container["envFrom"] == [{"configMapRef": {"name": "frontend-config-shadow"}}]
    ref = _env(container)["CURRENCY_SERVICE_ADDR"]["valueFrom"]["configMapKeyRef"]
    assert ref == {"name": "currency-config-shadow", "key": "CURRENCY_SERVICE_ADDR"}
    cm = _by_kind(bundle, "ConfigMap", "frontend-config-shadow")
    assert cm["data"]["PRODUCT_CATALOG_SERVICE_ADDR"] == (
        "productcatalogservice.boutique.svc.cluster.local:3550"
    )
    currency = _by_kind(bundle, "ConfigMap", "currency-config-shadow")
    assert currency["data"]["CURRENCY_SERVICE_ADDR"] == (
        "currencyservice.boutique.svc.cluster.local:7000"
    )


def test_patched_configmap_value_is_what_the_copy_gets(render_for):
    bundle, _, _ = render_for(
        {CART: ('REDIS_ADDR: "redis-cart:6379"', 'REDIS_ADDR: "redis-cart:6380"')}, "configmap_typo"
    )
    cm = _by_kind(bundle, "ConfigMap", "cartservice-config-shadow")
    assert cm["data"]["REDIS_ADDR"] == "redis-cart-shadow:6380"


def test_cartservice_gets_a_throwaway_redis(render_for):
    bundle, _, after = render_for({CART: ("memory: 128Mi", "memory: 256Mi")})
    cm = _by_kind(bundle, "ConfigMap", "cartservice-config-shadow")
    assert cm["data"]["REDIS_ADDR"] == "redis-cart-shadow:6379"
    redis = _by_kind(bundle, "Deployment", "redis-cart-shadow")
    prod_redis = after[ObjKey("Deployment", "boutique", "redis-cart")]
    assert _container(redis, "redis")["image"] == _container(prod_redis, "redis")["image"]
    svc = _by_kind(bundle, "Service", "redis-cart-shadow")
    assert svc["spec"]["selector"] == redis["spec"]["template"]["metadata"]["labels"]
    assert svc["spec"]["ports"][0]["port"] == 6379
    volumes = redis["spec"]["template"]["spec"]["volumes"]
    assert volumes == [{"name": "redis-data", "emptyDir": {}}]
    assert any("redis-cart" in s and "redis-cart-shadow" in s for s in bundle.substitutions)
    # No shadow object points at production redis.
    assert "redis-cart:" not in json.dumps(bundle.objects)
    assert "redis-cart.boutique" not in json.dumps(bundle.objects)


def test_services_without_redis_get_no_redis(render_for):
    bundle, _, _ = render_for({CATALOG: ("memory: 128Mi", "memory: 256Mi")})
    assert not any("redis" in o["metadata"]["name"] for o in bundle.objects)
    assert bundle.substitutions == ()


def test_requests_never_exceed_the_original_while_limits_keep_the_patch(render_for):
    bundle, _, _ = render_for(
        {
            CATALOG: (
                "memory: 64Mi\n            limits:\n              cpu: 200m\n"
                "              memory: 128Mi",
                "memory: 512Mi\n            limits:\n              cpu: 200m\n"
                "              memory: 768Mi",
            )
        }
    )
    resources = _container(_by_kind(bundle, "Deployment", "productcatalogservice-shadow"))[
        "resources"
    ]
    assert resources["requests"]["memory"] == "64Mi"
    assert resources["limits"]["memory"] == "768Mi"


def test_lowered_requests_are_kept(render_for):
    bundle, _, _ = render_for({CATALOG: ("cpu: 100m", "cpu: 50m")}, "stuck_rollout")
    resources = _container(_by_kind(bundle, "Deployment", "productcatalogservice-shadow"))[
        "resources"
    ]
    assert resources["requests"]["cpu"] == "50m"


def test_pod_gets_no_service_account_token_and_no_verdict_annotations(render_for):
    bundle, _, _ = render_for({FRONTEND: ("cpu: 200m", "cpu: 300m")}, "latency")
    dep = _by_kind(bundle, "Deployment", "frontend-shadow")
    pod = dep["spec"]["template"]["spec"]
    assert "serviceAccountName" not in pod
    assert pod["automountServiceAccountToken"] is False
    assert "verdict/config-hash" not in json.dumps(dep)
    for obj in bundle.objects:
        meta = obj["metadata"]
        assert set(meta) <= {"name", "namespace", "labels", "annotations"}
        assert "status" not in obj
        assert not any(k.startswith("verdict/") for k in meta.get("annotations", {}))


def test_inputs_are_not_mutated(git_repo, diff_of):
    files = read_tree(git_repo)
    before = parse_objects(files)
    after = parse_objects(apply_patch(files, diff_of({CART: ("memory: 128Mi", "memory: 256Mi")})))
    snapshot = copy.deepcopy(after)
    decision = decide(before, after, "oom")
    render_shadow(
        after[decision.target],
        before[decision.target],
        {k: after[k] for k in decision.configmaps},
        after,
        FT_ID,
    )
    assert after == snapshot


def test_added_labels_and_names_carry_no_fault_words(render_for):
    bundle, _, _ = render_for({CART: ("memory: 128Mi", "memory: 256Mi")})
    for obj in bundle.objects:
        added = [
            obj["metadata"]["name"],
            *obj["metadata"]["labels"],
            *map(str, obj["metadata"]["labels"].values()),
        ]
        for text in added:
            assert not any(w in text.lower() for w in FAULT_WORDS), text


def test_missing_redis_deployment_is_a_render_error(git_repo, diff_of):
    files = read_tree(git_repo)
    before = parse_objects(files)
    after = parse_objects(apply_patch(files, diff_of({CART: ("memory: 128Mi", "memory: 256Mi")})))
    redis = ObjKey("Deployment", "boutique", "redis-cart")
    del before[redis], after[redis]
    decision = decide(before, after, "oom")
    assert decision.testable, decision.reason
    with pytest.raises(ShadowRenderError, match="redis-cart"):
        render_shadow(
            after[decision.target],
            before[decision.target],
            {k: after[k] for k in decision.configmaps},
            after,
            FT_ID,
        )


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("100m", "0.1"),
        ("1", "1"),
        ("0.5", "0.5"),
        ("64Mi", str(64 * 2**20)),
        ("1Gi", str(2**30)),
        ("128M", str(128 * 10**6)),
        ("2k", "2000"),
    ],
)
def test_parse_quantity(text, value):
    from decimal import Decimal

    assert parse_quantity(text) == Decimal(value)


def test_parse_quantity_rejects_garbage():
    with pytest.raises(ShadowRenderError):
        parse_quantity("lots")


# --- tracing is off in the copy -------------------------------------------------------


def test_literal_tracing_switch_is_turned_off_and_recorded(render_for):
    bundle, _, _ = render_for({FRONTEND: ("cpu: 200m", "cpu: 300m")}, "latency")
    env = _env(_container(_by_kind(bundle, "Deployment", "frontend-shadow")))
    assert env["ENABLE_TRACING"] == {"name": "ENABLE_TRACING", "value": "0"}
    # Only read when tracing is on (verified in the v0.10.7 source), so it stays as is.
    assert env["COLLECTOR_SERVICE_ADDR"]["value"] == "otel-collector.monitoring:4317"
    notes = [s for s in bundle.substitutions if "ENABLE_TRACING" in s]
    assert notes == ["tracing off: ENABLE_TRACING=0 on container server"]


def test_tracing_switch_from_a_configmap_is_turned_off(render_for):
    bundle, _, _ = render_for({CART: ("memory: 128Mi", "memory: 256Mi")})
    env = _env(_container(_by_kind(bundle, "Deployment", "cartservice-shadow")))
    assert env["ENABLE_TRACING"] == {"name": "ENABLE_TRACING", "value": "0"}
    assert any("ENABLE_TRACING=0" in s for s in bundle.substitutions)


def test_tracing_switch_from_envfrom_is_overridden_by_explicit_env(git_repo, diff_of):
    files = read_tree(git_repo)
    before = parse_objects(files)
    after = parse_objects(apply_patch(files, diff_of({FRONTEND: ("cpu: 200m", "cpu: 300m")})))
    frontend = ObjKey("Deployment", "boutique", "frontend")
    for objects in (before, after):
        container = _container(objects[frontend])
        container["env"] = [e for e in container["env"] if e["name"] != "ENABLE_TRACING"]
    cm = ObjKey("ConfigMap", "boutique", "frontend-config")
    after[cm]["data"]["ENABLE_TRACING"] = "1"
    decision = decide(before, after, "latency")
    bundle = render_shadow(
        after[frontend], before[frontend], {k: after[k] for k in decision.configmaps}, after, FT_ID
    )
    env = _env(_container(_by_kind(bundle, "Deployment", "frontend-shadow")))
    assert env["ENABLE_TRACING"] == {"name": "ENABLE_TRACING", "value": "0"}
    assert any("ENABLE_TRACING=0" in s for s in bundle.substitutions)


def test_service_without_tracing_is_left_alone(render_for):
    bundle, _, _ = render_for({CATALOG: ("memory: 128Mi", "memory: 256Mi")})
    env = _env(_container(_by_kind(bundle, "Deployment", "productcatalogservice-shadow")))
    assert "ENABLE_TRACING" not in env
    assert bundle.substitutions == ()


@pytest.mark.parametrize(
    "addr",
    [
        "redis-cart.boutique:6379",
        "redis-cart.boutique.svc:6379",
        "redis-cart.boutique.svc.cluster.local:6379",
    ],
)
def test_every_form_of_production_redis_is_substituted(render_for, addr):
    bundle, _, _ = render_for(
        {CART: ('REDIS_ADDR: "redis-cart:6379"', f'REDIS_ADDR: "{addr}"')}, "configmap_typo"
    )
    cm = _by_kind(bundle, "ConfigMap", "cartservice-config-shadow")
    assert cm["data"]["REDIS_ADDR"] == "redis-cart-shadow:6379"


def test_leftover_production_redis_reference_refuses_to_render(render_for):
    # A key that isn't REDIS_ADDR still can't smuggle the production name into the copy.
    with pytest.raises(ShadowRenderError, match="production redis-cart"):
        render_for(
            {
                CART: (
                    'REDIS_ADDR: "redis-cart:6379"\n',
                    'REDIS_ADDR: "redis-cart:6379"\n  CACHE_URL: "redis://redis-cart:6379"\n',
                )
            },
            "configmap_typo",
        )


# --- requests never exceed the original's effective requests ---------------------------


def test_dropped_requests_fall_back_to_the_original_not_the_new_limit():
    # Kubernetes uses the limit as the request when none is set, so a patch that deletes
    # requests and raises the limit must not raise the copy's effective request.
    before = {
        "requests": {"cpu": "200m", "memory": "64Mi"},
        "limits": {"cpu": "300m", "memory": "128Mi"},
    }
    after = {"limits": {"cpu": "300m", "memory": "64Gi"}}
    out = clamp_requests(after, before)
    assert out == {
        "limits": {"cpu": "300m", "memory": "64Gi"},
        "requests": {"cpu": "200m", "memory": "64Mi"},
    }


def test_original_limit_counts_as_its_request_when_it_had_none():
    before = {"limits": {"memory": "128Mi"}}
    after = {"requests": {"memory": "512Mi"}, "limits": {"memory": "1Gi"}}
    assert clamp_requests(after, before)["requests"] == {"memory": "128Mi"}


def test_resource_the_original_never_requested_gets_an_explicit_zero():
    before = {"requests": {"cpu": "100m"}, "limits": {"cpu": "200m"}}
    after = {"requests": {"cpu": "100m"}, "limits": {"cpu": "200m", "memory": "1Gi"}}
    assert clamp_requests(after, before)["requests"] == {"cpu": "100m", "memory": "0"}


def test_no_limits_and_no_requests_stays_empty():
    assert clamp_requests({}, {"requests": {"cpu": "100m"}}) == {}


def test_clamp_does_not_mutate_inputs():
    before = {"requests": {"cpu": "200m"}}
    after = {"limits": {"cpu": "1"}}
    clamp_requests(after, before)
    assert after == {"limits": {"cpu": "1"}} and before == {"requests": {"cpu": "200m"}}


# --- codex round 1: redis by IP or indirect ConfigMap key, zero requests ----------------


@pytest.mark.parametrize(
    "addr", ["10.96.0.42:6379", "redis-cart.boutique.svc.cluster.local.:6379", "x.example:6379"]
)
def test_redis_addr_that_cannot_be_redirected_refuses_to_render(render_for, addr):
    with pytest.raises(ShadowRenderError, match="REDIS_ADDR"):
        render_for(
            {CART: ('REDIS_ADDR: "redis-cart:6379"', f'REDIS_ADDR: "{addr}"')}, "configmap_typo"
        )


def test_wrong_redis_host_stays_wrong_so_a_bad_fix_still_fails(render_for):
    bundle, _, _ = render_for(
        {CART: ('REDIS_ADDR: "redis-cart:6379"', 'REDIS_ADDR: "redis-kart:6379"')},
        "configmap_typo",
    )
    cm = _by_kind(bundle, "ConfigMap", "cartservice-config-shadow")
    assert cm["data"]["REDIS_ADDR"] == "redis-kart.boutique.svc.cluster.local:6379"


def test_redis_addr_read_from_another_configmap_key_is_checked(git_repo, diff_of):
    files = read_tree(git_repo)
    before = parse_objects(files)
    after = parse_objects(apply_patch(files, diff_of({CART: ("memory: 128Mi", "memory: 256Mi")})))
    cm = ObjKey("ConfigMap", "boutique", "cartservice-config")
    dep = ObjKey("Deployment", "boutique", "cartservice")
    after[cm]["data"]["CACHE"] = "10.96.0.42:6379"  # key name doesn't end in _ADDR
    redis_env = _env(_container(after[dep]))["REDIS_ADDR"]
    redis_env["valueFrom"]["configMapKeyRef"]["key"] = "CACHE"
    with pytest.raises(ShadowRenderError, match="REDIS_ADDR"):
        render_shadow(after[dep], before[dep], {cm: after[cm]}, after, FT_ID)


def test_redis_addr_from_configmap_becomes_a_checked_literal(render_for):
    bundle, _, _ = render_for({CART: ("memory: 128Mi", "memory: 256Mi")})
    env = _env(_container(_by_kind(bundle, "Deployment", "cartservice-shadow")))
    assert env["REDIS_ADDR"] == {"name": "REDIS_ADDR", "value": "redis-cart-shadow:6379"}


def test_zero_request_is_not_mistaken_for_missing():
    limit_one = {"limits": {"cpu": "1"}}
    zero_request = {"requests": {"cpu": 0}, "limits": {"cpu": "1"}}
    assert clamp_requests(limit_one, zero_request)["requests"] == {"cpu": 0}
    assert clamp_requests(zero_request, {"requests": {"cpu": "1"}})["requests"] == {"cpu": 0}
