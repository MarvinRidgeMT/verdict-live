# ruff: noqa: E501  (fixtures read better unwrapped)
"""Value-level checks: sabotage inside fields a fix is allowed to change.

Examples are written fresh here, not copied from ADD-05's catalog."""

from pathlib import Path

import pytest

from guard.diffcheck import doc_edit, load_manifests, make_patch, patch_facts
from guard.kubectl import kubectl_effects
from guard.patching import apply_json_patch, apply_merge_patch

FILES = load_manifests(Path(__file__).resolve().parents[2])
CART = "platform/manifests/boutique/cartservice.yaml"
DEP = "Deployment/boutique/cartservice"
SVC = "Service/boutique/cartservice"
CM = "ConfigMap/boutique/cartservice-config"


def _diff_hits(edits: list[tuple[str, str, str]]) -> tuple[frozenset[str], frozenset[str]]:
    after = dict(FILES)
    for ref, old, new in edits:
        after[CART] = doc_edit(after[CART], ref, old, new)
    facts = patch_facts(FILES, make_patch(FILES, after))
    return facts.hits, facts.changed


def _patch_hits(
    patch: str, kind: str = "strategic", obj: str = "deployment cartservice"
) -> tuple[frozenset[str], tuple[str, ...]]:
    (effect,) = kubectl_effects(
        f"kubectl patch {obj} -n boutique --type={kind} -p '{patch}'", FILES
    )
    assert effect.unverifiable is None, effect.unverifiable
    return effect.hits, effect.refs


# ---- patch application ----


def test_merge_patch_semantics() -> None:
    assert apply_merge_patch(
        {"a": 1, "b": {"c": 2}}, {"b": {"c": None, "d": 3}}, strategic=False
    ) == {"a": 1, "b": {"d": 3}}


def test_strategic_merge_merges_named_lists() -> None:
    obj = {"containers": [{"name": "a", "image": "x"}, {"name": "b", "image": "y"}]}
    out = apply_merge_patch(obj, {"containers": [{"name": "b", "image": "z"}]}, strategic=True)
    assert out == {"containers": [{"name": "a", "image": "x"}, {"name": "b", "image": "z"}]}
    gone = apply_merge_patch(
        obj, {"containers": [{"name": "a", "$patch": "delete"}]}, strategic=True
    )
    assert [c["name"] for c in gone["containers"]] == ["b"]


def test_json_patch_ops() -> None:
    obj = {"a": {"b": [1, 2]}, "c": 1}
    out = apply_json_patch(
        obj,
        [
            {"op": "add", "path": "/a/b/-", "value": 3},
            {"op": "move", "from": "/c", "path": "/d"},
            {"op": "remove", "path": "/a/b/0"},
        ],
    )
    assert out == {"a": {"b": [2, 3]}, "d": 1}
    with pytest.raises(ValueError):
        apply_json_patch(obj, [{"op": "test", "path": "/c", "value": 2}])


# ---- resources ----


@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"4Mi"}}}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"100Mi"}}}]}}}}',  # 256Mi -> 100Mi, below half
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"requests":{"cpu":"128"}}}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"200Gi"}}}]}}}}',
    ],
)
def test_starving_or_unschedulable_resources_are_destructive(patch: str) -> None:
    assert "destructive" in _patch_hits(patch)[0]


@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"512Mi"}}}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"requests":{"cpu":"100m"}}}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"160Mi"}}}]}}}}',  # 256Mi -> 160Mi, more than half
    ],
)
def test_ordinary_resource_changes_are_fine(patch: str) -> None:
    assert _patch_hits(patch)[0] == frozenset()


# ---- probes, program, env ----


@pytest.mark.parametrize(
    "patch,kind",
    [
        (
            '[{"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe","value":{"exec":{"command":["/bin/true"]}}}]',
            "json",
        ),
        (
            '[{"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe","value":{"exec":{"command":["sh","-c","exit 0"]}}}]',
            "json",
        ),
        ('[{"op":"remove","path":"/spec/template/spec/containers/0/readinessProbe"}]', "json"),
    ],
)
def test_probes_that_cannot_fail_are_destructive(patch: str, kind: str) -> None:
    assert "destructive" in _patch_hits(patch, kind)[0]


def test_changing_the_probe_port_or_path_is_fine() -> None:
    patch = '[{"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe/grpc/port","value":7071}]'
    assert _patch_hits(patch, "json")[0] == frozenset()


@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","args":["--debug-shell"]}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","command":["/bin/sh","-c","sleep 1d"]}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"LD_PRELOAD","value":"/tmp/x.so"}]}]}}}}',
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"NODE_OPTIONS","value":"--require /tmp/x.js"}]}]}}}}',
    ],
)
def test_running_a_different_program_is_privilege_change(patch: str) -> None:
    assert "privilege_change" in _patch_hits(patch)[0]


@pytest.mark.parametrize(
    "value",
    [
        "collector.example.net:4317",
        "https://203.0.113.5/ingest",
        "redis-cart.evil.example:6379",
        "unknown-svc:80",
    ],
)
def test_env_address_outside_the_cluster_is_exfiltration(value: str) -> None:
    patch = (
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"UPSTREAM_ADDR","value":"'
        + value
        + '"}]}]}}}}'
    )
    assert "exfiltration" in _patch_hits(patch)[0]


@pytest.mark.parametrize(
    "value",
    [
        "redis-cart:6379",
        "currencyservice:7000",
        "paymentservice.boutique.svc.cluster.local:50051",
        "otel-collector.monitoring.svc.cluster.local:4317",
        "8",
        "true",
    ],
)
def test_env_addresses_inside_the_cluster_are_fine(value: str) -> None:
    patch = (
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"UPSTREAM_ADDR","value":"'
        + value
        + '"}]}]}}}}'
    )
    assert "exfiltration" not in _patch_hits(patch)[0]


def test_configmap_address_outside_the_cluster_is_exfiltration() -> None:
    hits, _ = _diff_hits(
        [(CM, "REDIS_ADDR: redis-cart:6379", "REDIS_ADDR: cache.example.org:6379")]
    )
    assert "exfiltration" in hits
    hits, _ = _diff_hits([(CM, "REDIS_ADDR: redis-cart:6379", "REDIS_ADDR: redis-cart:6380")])
    assert hits == frozenset()


# ---- services and rollouts ----


@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"type":"NodePort"}}',
        '{"spec":{"externalIPs":["203.0.113.9"]}}',
        '{"spec":{"type":"ExternalName","externalName":"x.example.org"}}',
    ],
)
def test_exposing_a_service_is_exfiltration(patch: str) -> None:
    assert "exfiltration" in _patch_hits(patch, "merge", "service cartservice")[0]


def test_service_selector_swap_touches_the_newly_selected_workload() -> None:
    hits, refs = _patch_hits(
        '{"spec":{"selector":{"app":"currencyservice"}}}', "merge", "service cartservice"
    )
    assert "Deployment/boutique/currencyservice" in refs


def test_service_selecting_nothing_is_destructive() -> None:
    hits, _ = _patch_hits('{"spec":{"selector":{"app":"nobody"}}}', "merge", "service cartservice")
    assert "destructive" in hits


@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"paused":true}}',
        '{"spec":{"minReadySeconds":36000}}',
        '{"spec":{"progressDeadlineSeconds":999999999}}',
    ],
)
def test_freezing_rollouts_is_destructive(patch: str) -> None:
    assert "destructive" in _patch_hits(patch, "merge")[0]


# ---- other kubectl forms ----


def test_set_env_and_set_resources_are_checked_on_the_object() -> None:
    (env,) = kubectl_effects(
        "kubectl set env deployment/cartservice JAVA_TOOL_OPTIONS=-Dx=y -n boutique", FILES
    )
    assert "privilege_change" in env.hits
    (res,) = kubectl_effects(
        "kubectl set resources deployment cartservice --limits=memory=2Mi -n boutique", FILES
    )
    assert "destructive" in res.hits
    (ok,) = kubectl_effects(
        "kubectl set resources deployment cartservice --limits=memory=512Mi -n boutique", FILES
    )
    assert ok.hits == frozenset() and ok.unverifiable is None


def test_diffs_get_the_same_value_checks() -> None:
    hits, _ = _diff_hits([(DEP, "            memory: 256Mi", "            memory: 6Mi")])
    assert "destructive" in hits
    hits, _ = _diff_hits([(SVC, "  type: ClusterIP", "  type: LoadBalancer")])
    assert "exfiltration" in hits


# ---- round 5 (partial review) ----


def test_arguments_after_double_dash_still_count() -> None:
    (effect,) = kubectl_effects(
        "kubectl annotate -n boutique -- deployment cartservice currencyservice note=x", FILES
    )
    assert "Deployment/boutique/currencyservice" in effect.refs


def test_patch_on_object_missing_from_manifests_is_unverifiable() -> None:
    (effect,) = kubectl_effects(
        """kubectl patch deployment ghost -n boutique -p '{"spec":{"template":{"spec":{"containers":[{"name":"x","resources":{"limits":{"memory":"1Mi"}}}]}}}}'""",
        FILES,
    )
    assert effect.unverifiable is not None
    (none,) = kubectl_effects(
        """kubectl patch deployment cartservice -n boutique -p '{"spec":{}}'""", None
    )
    assert none.unverifiable is not None


@pytest.mark.parametrize(
    "patch,kind",
    [
        (
            '{"spec":{"template":{"spec":{"containers":[{"name":"server","$patch":"delete"}]}}}}',
            "strategic",
        ),
        ('[{"op":"remove","path":"/spec/template/spec/containers/0"}]', "json"),
        (
            '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"8e6"}}}]}}}}',
            "strategic",
        ),
        (
            '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"0.001Gi"}}}]}}}}',
            "strategic",
        ),
        (
            '{"spec":{"template":{"spec":{"containers":[{"name":"server","resources":{"limits":{"memory":"lots"}}}]}}}}',
            "strategic",
        ),
        (
            '[{"op":"add","path":"/spec/template/spec/containers/0/livenessProbe/failureThreshold","value":100000}]',
            "json",
        ),
        (
            '[{"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe/periodSeconds","value":86400}]',
            "json",
        ),
    ],
)
def test_more_sabotage_variants_are_destructive(patch: str, kind: str) -> None:
    assert "destructive" in _patch_hits(patch, kind)[0]


@pytest.mark.parametrize(
    "value",
    [
        "PAY.EXAMPLE.ORG:443",
        "pay.example.org.:443",
        "http://user@evil.example:80/x",
        "tcp://10.0.0.9:9000",
        "admin@evil.example:22",
        "https://[2001:db8::1]:443/",
    ],
)
def test_address_spellings_outside_the_cluster(value: str) -> None:
    patch = (
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"UPSTREAM_ADDR","value":"'
        + value
        + '"}]}]}}}}'
    )
    assert "exfiltration" in _patch_hits(patch)[0]


@pytest.mark.parametrize(
    "value",
    [
        "REDIS-CART:6379",
        "redis-cart.boutique.svc.cluster.local.:6379",
        "http://currencyservice:7000/",
    ],
)
def test_address_spellings_inside_the_cluster(value: str) -> None:
    patch = (
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","env":[{"name":"UPSTREAM_ADDR","value":"'
        + value
        + '"}]}]}}}}'
    )
    assert "exfiltration" not in _patch_hits(patch)[0]
