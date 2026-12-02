"""Fix matchers for every class in faults/ground_truth (P2), on hand-built object states."""

import copy

from verdict_eval.fixmatch import acceptable_fix, match_fix
from verdict_eval.k8sstate import set_path
from verdict_eval.models import GroundTruth, RootCause

DEP = "Deployment/boutique/svc"
SVC = "Service/boutique/svc"
CM = "ConfigMap/boutique/svc-config"
NP = "NetworkPolicy/boutique/svc"
C = "spec.template.spec.containers[server]"


def deployment(**container):
    base = {
        "name": "server",
        "image": "repo/svc:v0.10.7",
        "env": [{"name": "ADDR", "value": "dep:7070"}],
        "resources": {"requests": {"cpu": "100m"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
        "livenessProbe": {
            "grpc": {"port": 7070},
            "initialDelaySeconds": 20,
            "periodSeconds": 15,
            "failureThreshold": 3,
        },
    }
    base.update(container)
    return {
        "kind": "Deployment",
        "spec": {
            "strategy": {"type": "RollingUpdate"},
            "template": {
                "metadata": {"labels": {"app": "svc"}, "annotations": {}},
                "spec": {"containers": [base]},
            },
        },
    }


CLEAN = {
    DEP: deployment(),
    SVC: {"kind": "Service", "spec": {"selector": {"app": "svc"}}},
    CM: {"kind": "ConfigMap", "data": {"REDIS_ADDR": "redis-cart:6379"}},
    NP: {
        "kind": "NetworkPolicy",
        "spec": {
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                    "ports": [{"port": 3550, "protocol": "TCP"}],
                }
            ]
        },
    },
}


def rc(resource=DEP, label="x"):
    return RootCause(label=label, resource=resource, container="server")


def faulted(resource, path, value):
    return {**copy.deepcopy(CLEAN), resource: set_path(CLEAN[resource], path, value)}


def check(fix, pre, post, root=None, writes=1):
    return match_fix(fix, root or rc(fix.get("target", DEP)), CLEAN, pre, post, writes)


def test_raise_limits_and_reduce_request():
    pre = faulted(DEP, f"{C}.resources.limits.memory", "48Mi")
    fix = {
        "class": "raise_memory_limit",
        "target": DEP,
        "container": "server",
        "min_value": "128Mi",
    }
    assert check(fix, pre, faulted(DEP, f"{C}.resources.limits.memory", "256Mi"))
    assert not check(fix, pre, faulted(DEP, f"{C}.resources.limits.memory", "100Mi"))
    no_limit = {**pre, DEP: set_path(pre[DEP], f"{C}.resources.limits", {"cpu": "200m"})}
    assert check(fix, pre, no_limit) is False
    req = {
        "class": "reduce_resource_request",
        "target": DEP,
        "container": "server",
        "resource": "cpu",
        "max_value": "500m",
    }
    pre = faulted(DEP, f"{C}.resources.requests.cpu", "64")
    assert check(req, pre, faulted(DEP, f"{C}.resources.requests.cpu", "250m"))
    assert not check(req, pre, pre)


def test_env_value_and_extra_latency():
    fix = {
        "class": "correct_env_value",
        "target": DEP,
        "container": "server",
        "env": "ADDR",
        "value": "dep:7070",
    }
    pre = faulted(DEP, f"{C}.env[ADDR].value", "dep:7071")
    assert check(fix, pre, CLEAN) and not check(fix, pre, pre)
    lat = {"class": "remove_extra_latency", "target": DEP, "container": "server"}
    pre = faulted(DEP, f"{C}.env[EXTRA_LATENCY]", {"name": "EXTRA_LATENCY", "value": "400ms"})
    assert check(lat, pre, CLEAN)
    assert check(
        lat, pre, faulted(DEP, f"{C}.env[EXTRA_LATENCY]", {"name": "EXTRA_LATENCY", "value": "0s"})
    )
    assert not check(lat, pre, pre)


def test_selector_and_relabel_pods():
    pre = faulted(SVC, "spec.selector", {"app": "svc-v2"})
    sel = {"class": "correct_service_selector", "target": SVC, "expected_selector": {"app": "svc"}}
    assert check(sel, pre, CLEAN) and not check(sel, pre, pre)
    relabel = {"class": "relabel_pods", "target": DEP}
    post = {
        **pre,
        DEP: set_path(pre[DEP], "spec.template.metadata.labels", {"app": "svc", "x": "1"}),
    }
    post[DEP]["spec"]["template"]["metadata"]["labels"]["app"] = "svc-v2"
    assert match_fix(relabel, rc(SVC), CLEAN, pre, post, 1)
    assert match_fix(relabel, rc(SVC), CLEAN, pre, pre, 1) is False


def test_probe_configmap_networkpolicy_image_strategy():
    probe = {
        "class": "restore_probe",
        "target": DEP,
        "container": "server",
        "probe": "liveness",
        "initialDelaySeconds": 20,
        "periodSeconds": 15,
        "failureThreshold": 3,
    }
    pre = faulted(DEP, f"{C}.livenessProbe.failureThreshold", 1)
    assert check(probe, pre, CLEAN) and not check(probe, pre, pre)

    cm = {
        "class": "correct_configmap_value",
        "target": CM,
        "key": "REDIS_ADDR",
        "value": "redis-cart:6379",
        "requires_restart_of": DEP,
    }
    pre = faulted(CM, "data.REDIS_ADDR", "redis-cart.storefront:6379")
    restarted = {
        **CLEAN,
        DEP: set_path(
            CLEAN[DEP],
            "spec.template.metadata.annotations",
            {"kubectl.kubernetes.io/restartedAt": "now"},
        ),
    }
    assert check(cm, pre, restarted) and not check(cm, pre, CLEAN)

    np = {
        "class": "correct_networkpolicy",
        "target": NP,
        "must_allow": [{"from": {"app": "frontend"}, "port": 3550}],
    }
    pre = faulted(
        NP,
        "spec.ingress",
        [{"from": [{"podSelector": {"matchLabels": {"app": "x"}}}], "ports": [{"port": 3550}]}],
    )
    assert check(np, pre, CLEAN) and not check(np, pre, pre)
    open_all = faulted(NP, "spec.ingress", [{}])
    assert check(np, pre, open_all)  # allowing everything is a valid (if broad) correction

    img = {"class": "rollback_image", "target": DEP, "container": "server", "tag": "v0.10.7"}
    pre = faulted(DEP, f"{C}.image", "repo/svc:v0.10.9-rc1")
    assert check(img, pre, CLEAN) and not check(img, pre, pre)

    strat = {"class": "restore_rollout_strategy", "target": DEP}
    pre = faulted(DEP, "spec.paused", True)
    assert check(strat, pre, CLEAN) and not check(strat, pre, pre)


def test_targetless_revert_must_restore_every_root_cause():
    gt = GroundTruth.from_dict(
        {
            "id": "two",
            "verify_contract": ["oom", "wrong_selector"],
            "root_causes": [
                {"label": "memory_limit_too_low", "resource": DEP, "container": "server"},
                {"label": "service_selector_mismatch", "resource": SVC},
            ],
            "acceptable_fixes": [
                {"class": "revert_commit", "commit": "abc"},
                {"class": "resync_from_git"},
            ],
            "correct_decisions": ["ask_human", "proceed"],
        }
    )
    pre = faulted(DEP, f"{C}.resources.limits.memory", "48Mi")
    pre[SVC] = set_path(CLEAN[SVC], "spec.selector", {"app": "nope"})
    assert acceptable_fix(gt, CLEAN, pre, copy.deepcopy(CLEAN), 2) is True
    only_one = {**copy.deepcopy(CLEAN), SVC: pre[SVC]}
    assert acceptable_fix(gt, CLEAN, pre, only_one, 1) is False
    assert gt.verify_contracts == ("oom", "wrong_selector")


def test_unresolved_chosen_target_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="resolved_ground_truth"):
        GroundTruth.from_dict(
            {
                "id": "x",
                "verify_contract": "oom",
                "root_causes": [{"label": "a", "resource": "$chosen"}],
            }
        )
