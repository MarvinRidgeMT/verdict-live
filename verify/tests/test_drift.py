"""Drift: live state that Git does not have (seen live on Dec 1).

`kubectl diff --server-side` only shows what applying Git *would change*. A field removed
in Git stays live whenever another field manager co-owns it (P2's clear used `kubectl
replace`), so server-side apply never removes it and the diff is empty, although live and
Git differ. verify must still call that drift.
"""

from __future__ import annotations

from verify.drift import extra_list_items

GIT = {
    "spec": {
        "template": {
            "spec": {
                "containers": [
                    {
                        "name": "server",
                        "env": [{"name": "PORT", "value": "8080"}],
                        "ports": [{"containerPort": 8080}],
                    }
                ]
            }
        }
    }
}


def _live(**container_extra) -> dict:
    container = {
        "name": "server",
        "env": [{"name": "PORT", "value": "8080"}],
        "ports": [{"containerPort": 8080, "protocol": "TCP"}],  # server default
        "imagePullPolicy": "IfNotPresent",  # server default
        **container_extra,
    }
    return {
        "spec": {"template": {"spec": {"containers": [container], "dnsPolicy": "ClusterFirst"}}}
    }


def test_server_defaults_are_not_drift():
    assert extra_list_items(GIT, _live()) == []


def test_an_env_var_removed_in_git_but_still_live_is_drift():
    live = _live(
        env=[{"name": "PORT", "value": "8080"}, {"name": "CHECKOUT_SERVICE_ADDR", "value": "x"}]
    )
    extras = extra_list_items(GIT, live)
    assert extras == ["spec.template.spec.containers[server].env[CHECKOUT_SERVICE_ADDR]: live only"]


def test_an_extra_container_is_drift():
    live = _live()
    live["spec"]["template"]["spec"]["containers"].append({"name": "sidecar"})
    assert extra_list_items(GIT, live) == ["spec.template.spec.containers[sidecar]: live only"]


def test_a_list_git_does_not_mention_at_all_is_left_to_the_server_diff():
    # e.g. volumes added by nobody in Git: only lists Git defines are compared item by item
    live = _live()
    live["spec"]["template"]["spec"]["volumes"] = [{"name": "x"}]
    assert extra_list_items(GIT, live) == []
