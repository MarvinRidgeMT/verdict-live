"""Strategic-merge delta: only the fields a fix changed, so other live state (including a
drift fault on the same object) is left exactly as it was."""

from __future__ import annotations

import copy

from verify.fakes import deployment
from verify.smp import apply_delta, delta


def _spec(obj):
    return {k: obj[k] for k in ("apiVersion", "kind", "metadata", "spec")}


def test_identical_objects_give_empty_delta():
    d = _spec(deployment("cartservice"))
    assert delta(d, copy.deepcopy(d)) == {}


def test_memory_limit_change_touches_only_that_leaf():
    old = _spec(deployment("cartservice", memory_limit="64Mi"))
    new = _spec(deployment("cartservice", memory_limit="256Mi"))
    assert delta(old, new) == {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{"name": "server", "resources": {"limits": {"memory": "256Mi"}}}]
                }
            }
        }
    }


def test_env_var_added_and_removed_use_merge_keys():
    old = _spec(
        deployment("frontend", env=[{"name": "A", "value": "1"}, {"name": "B", "value": "2"}])
    )
    new = _spec(
        deployment("frontend", env=[{"name": "A", "value": "1"}, {"name": "C", "value": "3"}])
    )
    containers = delta(old, new)["spec"]["template"]["spec"]["containers"]
    assert containers == [
        {
            "name": "server",
            "env": [
                {"name": "C", "value": "3"},
                {"name": "B", "$patch": "delete"},
            ],
        }
    ]


def test_configmap_data_key_changed_and_removed():
    old = {"kind": "ConfigMap", "data": {"REDIS_ADDR": "redis-cart:6380", "X": "1"}}
    new = {"kind": "ConfigMap", "data": {"REDIS_ADDR": "redis-cart:6379"}}
    assert delta(old, new) == {"data": {"REDIS_ADDR": "redis-cart:6379", "X": None}}


def test_networkpolicy_ingress_list_is_replaced_whole():
    old = {"kind": "NetworkPolicy", "spec": {"ingress": [{"ports": [{"port": 3550}]}]}}
    new = {"kind": "NetworkPolicy", "spec": {"ingress": [{"ports": [{"port": 3551}]}]}}
    assert delta(old, new) == {"spec": {"ingress": [{"ports": [{"port": 3551}]}]}}


def test_service_ports_merge_by_port():
    old = {"kind": "Service", "spec": {"ports": [{"port": 80, "targetPort": 8080}]}}
    new = {"kind": "Service", "spec": {"ports": [{"port": 80, "targetPort": 8081}]}}
    assert delta(old, new) == {"spec": {"ports": [{"port": 80, "targetPort": 8081}]}}


def test_container_ports_merge_by_container_port():
    old = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"name": "s", "ports": [{"containerPort": 8080, "name": "http"}]}
                    ]
                }
            }
        }
    }
    new = copy.deepcopy(old)
    new["spec"]["template"]["spec"]["containers"][0]["ports"][0]["name"] = "web"
    assert delta(old, new)["spec"]["template"]["spec"]["containers"][0]["ports"] == [
        {"containerPort": 8080, "name": "web"}
    ]


def test_delta_preserves_unrelated_drift_when_applied_to_live():
    git_before = _spec(deployment("cartservice", memory_limit="256Mi"))
    git_after = copy.deepcopy(git_before)
    git_after["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["cpu"] = "500m"
    live = _spec(deployment("cartservice", memory_limit="64Mi"))  # drift fault
    patched = apply_delta(live, delta(git_before, git_after))
    limits = patched["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
    assert limits == {"cpu": "500m", "memory": "64Mi"}  # bad fix applied, fault untouched


def test_inverse_delta_restores_exactly():
    before = _spec(
        deployment("cartservice", memory_limit="64Mi", env=[{"name": "A", "value": "1"}])
    )
    after = _spec(
        deployment(
            "cartservice",
            memory_limit="512Mi",
            env=[{"name": "A", "value": "1"}, {"name": "B", "value": "2"}],
        )
    )
    forward = apply_delta(copy.deepcopy(before), delta(before, after))
    assert forward == after
    assert apply_delta(forward, delta(after, before)) == before


def test_volume_mounts_merge_by_mount_path():
    old = {
        "spec": {
            "containers": [
                {
                    "name": "s",
                    "volumeMounts": [
                        {"name": "cfg", "mountPath": "/a"},
                        {"name": "cfg", "mountPath": "/b"},
                    ],
                }
            ]
        }
    }
    new = copy.deepcopy(old)
    new["spec"]["containers"][0]["volumeMounts"][1]["readOnly"] = True
    assert delta(old, new)["spec"]["containers"][0]["volumeMounts"] == [
        {"mountPath": "/b", "readOnly": True}
    ]


def test_restrict_keeps_only_paths_in_the_mask():
    from verify.smp import restrict

    patch = {
        "spec": {
            "replicas": 2,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "resources": {"limits": {"cpu": "200m", "memory": "64Mi"}},
                        },
                        {"name": "sidecar", "image": "x:1"},
                    ]
                }
            },
        }
    }
    mask = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{"name": "server", "resources": {"limits": {"cpu": "300m"}}}]
                }
            }
        }
    }
    assert restrict(patch, mask) == {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{"name": "server", "resources": {"limits": {"cpu": "200m"}}}]
                }
            }
        }
    }


def test_restrict_keeps_deletions_and_whole_replaced_lists():
    from verify.smp import restrict

    patch = {"spec": {"args": ["a"], "note": None, "other": 1}}
    mask = {"spec": {"args": ["b"], "note": "added by the fix"}}
    assert restrict(patch, mask) == {"spec": {"args": ["a"], "note": None}}


def test_apply_delta_replaces_lists_of_plain_values():
    # Found adopting a NetworkPolicy: policyTypes is a list of strings, and _apply_list
    # assumed dict items (would also crash undo's already_at on e.g. container args).
    from verify.smp import apply_delta

    obj = {"spec": {"policyTypes": ["Ingress"], "args": ["a", "b"]}}
    out = apply_delta(obj, {"spec": {"policyTypes": ["Ingress", "Egress"], "args": ["c"]}})
    assert out == {"spec": {"policyTypes": ["Ingress", "Egress"], "args": ["c"]}}
