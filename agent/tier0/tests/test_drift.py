import copy

from agent.tier0.drift import detect

HEAD = {
    "kind": "Deployment",
    "metadata": {"name": "cartservice"},
    "spec": {
        "template": {
            "spec": {
                "containers": [
                    {
                        "name": "server",
                        "image": "x:v0.10.7",
                        "env": [{"name": "REDIS_ADDR", "value": "redis-cart:6379"}],
                        "resources": {
                            "requests": {"cpu": "200m", "memory": "64Mi"},
                            "limits": {"cpu": "500m", "memory": "256Mi"},
                        },
                        "readinessProbe": {"initialDelaySeconds": 15, "grpc": {"port": 7070}},
                    }
                ]
            }
        }
    },
}

SYNC = {
    "manager": "verdict-sync",
    "operation": "Apply",
    "time": "2026-12-02T08:00:00Z",
    "fieldsV1": {
        "f:spec": {
            "f:template": {
                "f:spec": {
                    "f:containers": {
                        'k:{"name":"server"}': {"f:resources": {"f:limits": {"f:memory": {}}}}
                    }
                }
            }
        }
    },
}


def live_with(mutate=None, managers=()):
    obj = copy.deepcopy(HEAD)
    c = obj["spec"]["template"]["spec"]["containers"][0]
    # API server defaults: these must never count as drift.
    c["readinessProbe"].update({"periodSeconds": 10, "timeoutSeconds": 1, "failureThreshold": 3})
    c["resources"]["limits"]["memory"] = "256Mi"
    if mutate:
        mutate(c)
    obj["metadata"]["managedFields"] = [SYNC, *managers]
    return obj


def patch_mgr(field_tree, time="2026-12-02T10:02:00Z", manager="kubectl-patch", subresource=None):
    entry = {
        "manager": manager,
        "operation": "Update",
        "time": time,
        "fieldsV1": {
            "f:spec": {
                "f:template": {"f:spec": {"f:containers": {'k:{"name":"server"}': field_tree}}}
            }
        },
    }
    if subresource:
        entry["subresource"] = subresource
    return entry


def test_defaults_without_a_foreign_owner_are_not_drift():
    assert detect(live_with(), HEAD, "server", ("resources", "env", "probes")) is None


def test_memory_limit_patched_out_of_band_is_drift_with_time():
    live = live_with(
        lambda c: c["resources"]["limits"].update(memory="40Mi"),
        [patch_mgr({"f:resources": {"f:limits": {"f:memory": {}}}})],
    )
    d = detect(live, HEAD, "server", ("resources",))
    assert d.field == "resources" and d.manager == "kubectl-patch"
    assert d.time == "2026-12-02T10:02:00Z"


def test_foreign_owner_but_same_value_is_not_drift():
    live = live_with(managers=[patch_mgr({"f:resources": {"f:limits": {"f:memory": {}}}})])
    assert detect(live, HEAD, "server", ("resources",)) is None


def test_drift_outside_watched_fields_is_ignored():
    live = live_with(lambda c: c.update(image="x:bad"), [patch_mgr({"f:image": {}})])
    assert detect(live, HEAD, "server", ("resources",)) is None
    assert detect(live, HEAD, "server", ("image",)).field == "image"


def test_status_subresource_and_apply_managers_are_not_drift():
    live = live_with(
        lambda c: c["resources"]["limits"].update(memory="40Mi"),
        [patch_mgr({"f:resources": {"f:limits": {"f:memory": {}}}}, subresource="status")],
    )
    assert detect(live, HEAD, "server", ("resources",)) is None


def test_env_removed_out_of_band_is_drift():
    live = live_with(lambda c: c.update(env=[]), [patch_mgr({"f:env": {}})])
    assert detect(live, HEAD, "server", ("env",)).field == "env"


def test_service_selector_drift():
    head = {
        "kind": "Service",
        "metadata": {"name": "cartservice"},
        "spec": {"selector": {"app": "cartservice"}},
    }
    live = copy.deepcopy(head)
    live["spec"]["selector"] = {"app": "cart"}
    live["metadata"]["managedFields"] = [
        {
            "manager": "kubectl-patch",
            "operation": "Update",
            "time": "2026-12-02T10:02:00Z",
            "fieldsV1": {"f:spec": {"f:selector": {}}},
        }
    ]
    assert detect(live, head, None, ("selector",)).field == "selector"
