import copy

from agent.tier1.drift import compare, touches_cause
from agent.tier1.observe import Lookup

GIT_DEPLOY = {
    "kind": "Deployment",
    "metadata": {"name": "checkoutservice"},
    "spec": {
        "replicas": 1,
        "template": {
            "metadata": {"labels": {"app": "checkoutservice"}},
            "spec": {
                "containers": [
                    {
                        "name": "server",
                        "image": "repo/checkout:v0.10.7",
                        "env": [
                            {"name": "PORT", "value": "5050"},
                            {"name": "PAYMENT_SERVICE_ADDR", "value": "paymentservice:50051"},
                        ],
                        "resources": {"limits": {"memory": "128Mi"}},
                        "readinessProbe": {"grpc": {"port": 5050}},
                    }
                ]
            },
        },
    },
}


def live_of(git, mutate=None):
    """Live = Git plus the defaults the API server adds, then an optional drift."""
    live = copy.deepcopy(git)
    live["status"] = {"readyReplicas": 1}
    c = live["spec"]["template"]["spec"]["containers"][0]
    c["readinessProbe"].update({"periodSeconds": 10, "timeoutSeconds": 1})
    c["terminationMessagePath"] = "/dev/termination-log"
    live["spec"]["template"]["metadata"]["annotations"] = {"kubectl.kubernetes.io/restartedAt": "x"}
    if mutate:
        mutate(live)
    return Lookup("ok", live)


def env(live):
    return live["spec"]["template"]["spec"]["containers"][0]["env"]


def test_server_defaults_are_not_drift():
    d = compare(GIT_DEPLOY, live_of(GIT_DEPLOY), "Deployment")
    assert d.state == "in_sync" and d.paths == ()


def test_a_removed_env_var_is_drift():
    d = compare(GIT_DEPLOY, live_of(GIT_DEPLOY, lambda lv: env(lv).pop(1)), "Deployment")
    assert d.state == "drifted"
    assert any("env" in p and "PAYMENT_SERVICE_ADDR" in p for p in d.paths)


def test_an_added_env_var_is_drift():
    d = compare(
        GIT_DEPLOY,
        live_of(GIT_DEPLOY, lambda lv: env(lv).append({"name": "EXTRA_LATENCY", "value": "2s"})),
        "Deployment",
    )
    assert d.state == "drifted" and any("EXTRA_LATENCY" in p for p in d.paths)


def test_a_changed_value_is_drift_but_fields_outside_the_fix_scope_are_not():
    def mutate(lv):
        lv["spec"]["replicas"] = 3  # not a field a fix may touch
        lv["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "24Mi"

    d = compare(GIT_DEPLOY, live_of(GIT_DEPLOY, mutate), "Deployment")
    assert d.state == "drifted"
    assert d.paths == ("spec.template.spec.containers.[name=server].resources.limits.memory",)


def test_configmap_and_networkpolicy_drift():
    git_cm = {"kind": "ConfigMap", "metadata": {"name": "c"}, "data": {"REDIS_ADDR": "redis:6379"}}
    live_cm = copy.deepcopy(git_cm)
    live_cm["data"]["REDIS_ADDR"] = "redis-cart:6380"
    assert compare(git_cm, Lookup("ok", live_cm), "ConfigMap").paths == ("data.REDIS_ADDR",)
    git_np = {
        "kind": "NetworkPolicy",
        "metadata": {"name": "x"},
        "spec": {"ingress": [{"ports": [{"port": 3550}]}]},
    }
    live_np = copy.deepcopy(git_np)
    live_np["spec"]["ingress"][0]["ports"][0]["protocol"] = "TCP"  # a default: not drift
    assert compare(git_np, Lookup("ok", live_np), "NetworkPolicy").state == "in_sync"
    live_np["spec"]["ingress"][0]["ports"][0]["port"] = 3555
    assert compare(git_np, Lookup("ok", live_np), "NetworkPolicy").state == "drifted"


def test_not_in_git_and_unknown():
    assert compare(None, Lookup("ok", {"kind": "NetworkPolicy"}), "NetworkPolicy").state == (
        "not_in_git"
    )
    assert compare(None, Lookup("not_found", None), "NetworkPolicy").state == "unknown"
    assert compare(GIT_DEPLOY, Lookup("error", None), "Deployment").state == "unknown"


def test_touches_cause_maps_labels_to_their_fields():
    removed = compare(GIT_DEPLOY, live_of(GIT_DEPLOY, lambda lv: env(lv).pop(1)), "Deployment")
    assert touches_cause(removed, "missing_env_var")
    assert not touches_cause(removed, "memory_limit_too_low")
    assert not touches_cause(removed, "benign_noise")


def test_configmap_keys_with_dots_still_match_the_cause():
    git_cm = {"kind": "ConfigMap", "metadata": {"name": "c"}, "data": {"app.properties": "a=1"}}
    live_cm = copy.deepcopy(git_cm)
    live_cm["data"]["app.properties"] = "a=2"
    d = compare(git_cm, Lookup("ok", live_cm), "ConfigMap")
    assert d.raw == (("data", "app.properties"),) and touches_cause(d, "configmap_value_wrong")
