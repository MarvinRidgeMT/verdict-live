"""Drift refusal: a live target (or a ConfigMap it reads) that differs from Git HEAD.

Fixtures are real objects read from kind-verdict on 2026-12-01 (`kubectl get -o json
--show-managed-fields`) next to the Git manifests they were synced from. In them,
`kubectl-patch` owns a few fields whose values equal Git again, a real leftover from an
earlier patch-and-undo, which must not count as drift.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from verify.shadow.drift import DRIFT_REASON, check_drift, drift_paths
from verify.shadow.manifests import ObjKey, parse_objects

FIXTURES = Path(__file__).parent / "fixtures" / "drift"
NS = "boutique"
CART = ObjKey("Deployment", NS, "cartservice")
CART_CM = ObjKey("ConfigMap", NS, "cartservice-config")
FRONTEND = ObjKey("Deployment", NS, "frontend")
FRONTEND_CM = ObjKey("ConfigMap", NS, "frontend-config")


def _head() -> dict[ObjKey, dict[str, Any]]:
    files = {p.name: p.read_text(encoding="utf-8") for p in FIXTURES.glob("*.yaml")}
    return parse_objects(files)


def _live() -> dict[ObjKey, dict[str, Any]]:
    out = {}
    for path in FIXTURES.glob("*.live.json"):
        obj = json.loads(path.read_text(encoding="utf-8"))
        out[ObjKey(obj["kind"], obj["metadata"]["namespace"], obj["metadata"]["name"])] = obj
    return out


def _container(obj: dict[str, Any], name: str = "server") -> dict[str, Any]:
    for c in obj["spec"]["template"]["spec"]["containers"]:
        if c["name"] == name:
            return c
    raise AssertionError(name)


def _own(obj: dict[str, Any], manager: str, fields: dict[str, Any], **extra: Any) -> None:
    """Record that `manager` (an Update, like `kubectl patch`) owns `fields`."""
    obj["metadata"]["managedFields"].append(
        {
            "manager": manager,
            "operation": "Update",
            "fieldsType": "FieldsV1",
            "fieldsV1": fields,
            **extra,
        }
    )


def _container_fields(inner: dict[str, Any]) -> dict[str, Any]:
    return {"f:spec": {"f:template": {"f:spec": {"f:containers": {'k:{"name":"server"}': inner}}}}}


def _disown(obj: dict[str, Any], *path: str) -> None:
    """Remove a field from every manager's set, as the API server does when it's deleted."""
    for entry in obj["metadata"]["managedFields"]:
        node = entry["fieldsV1"]
        for key in path[:-1]:
            node = node.get(key)
            if node is None:
                break
        else:
            node.pop(path[-1], None)


# --- clean objects -----------------------------------------------------------------


@pytest.mark.parametrize("key", [CART, CART_CM, FRONTEND, FRONTEND_CM])
def test_synced_live_objects_have_no_drift(key: ObjKey) -> None:
    assert drift_paths(_head()[key], _live()[key]) == []


def test_same_value_patch_is_not_drift() -> None:
    # kubectl-patch owns resources.limits.cpu in the real fixture, with Git's value.
    live = _live()[CART]
    owners = [m["manager"] for m in live["metadata"]["managedFields"]]
    assert "kubectl-patch" in owners
    assert drift_paths(_head()[CART], live) == []


def test_quantities_compare_by_value() -> None:
    head, live = _head()[CART], _live()[CART]
    _container(head)["resources"]["limits"]["cpu"] = "0.5"
    _container(live)["resources"]["requests"]["memory"] = str(64 * 1024 * 1024)
    assert drift_paths(head, live) == []


def test_allowed_annotations_are_not_drift() -> None:
    live = _live()[CART]
    tmpl = live["spec"]["template"]["metadata"]
    tmpl["annotations"]["kubectl.kubernetes.io/restartedAt"] = "2026-12-01T00:00:00Z"
    tmpl["annotations"]["verdict/config-hash"] = "0000000000000000"
    _own(
        live,
        "kubectl-rollout",
        {
            "f:spec": {
                "f:template": {
                    "f:metadata": {"f:annotations": {"f:kubectl.kubernetes.io/restartedAt": {}}}
                }
            }
        },
    )
    assert drift_paths(_head()[CART], live) == []


def test_rollout_restart_alone_is_not_drift() -> None:
    # A restart doesn't change what the pods run, so the copy still tests the right thing.
    live = _live()[CART]
    live["spec"]["template"]["metadata"]["annotations"]["kubectl.kubernetes.io/restartedAt"] = "x"
    _own(
        live,
        "kubectl-rollout",
        {
            "f:spec": {
                "f:template": {
                    "f:metadata": {"f:annotations": {"f:kubectl.kubernetes.io/restartedAt": {}}}
                }
            }
        },
    )
    assert drift_paths(_head()[CART], live) == []


def test_size_limit_compares_by_value() -> None:
    head, live = _head()[CART], _live()[CART]
    head["spec"]["template"]["spec"]["volumes"] = [
        {"name": "tmp", "emptyDir": {"sizeLimit": "1024Mi"}}
    ]
    live["spec"]["template"]["spec"]["volumes"] = [
        {"name": "tmp", "emptyDir": {"sizeLimit": "1Gi"}}
    ]
    assert drift_paths(head, live) == []


# --- Deployment drift ----------------------------------------------------------------


def test_changed_value_is_drift() -> None:
    live = _live()[CART]
    _container(live)["resources"]["limits"]["memory"] = "32Mi"
    _own(live, "kubectl-patch", _container_fields({"f:resources": {"f:limits": {"f:memory": {}}}}))
    assert drift_paths(_head()[CART], live) == [
        "spec.template.spec.containers[server].resources.limits.memory"
    ]


def test_removed_field_is_drift() -> None:
    live = _live()[CART]
    del _container(live)["readinessProbe"]
    _disown(
        live,
        "f:spec",
        "f:template",
        "f:spec",
        "f:containers",
        'k:{"name":"server"}',
        "f:readinessProbe",
    )
    assert drift_paths(_head()[CART], live) == [
        "spec.template.spec.containers[server].readinessProbe"
    ]


def test_added_env_var_is_drift() -> None:
    live = _live()[CART]
    _container(live)["env"].append({"name": "EXTRA", "value": "1"})
    _own(
        live,
        "kubectl-patch",
        _container_fields(
            {"f:env": {'k:{"name":"EXTRA"}': {".": {}, "f:name": {}, "f:value": {}}}}
        ),
    )
    assert drift_paths(_head()[CART], live) == ["spec.template.spec.containers[server].env[EXTRA]"]


def test_added_map_field_is_drift() -> None:
    # A field Git never sets (and the API server never defaults) only shows up as ownership.
    live = _live()[CART]
    _container(live)["resources"]["limits"]["ephemeral-storage"] = "1Gi"
    _own(
        live,
        "kubectl-patch",
        _container_fields({"f:resources": {"f:limits": {"f:ephemeral-storage": {}}}}),
    )
    assert drift_paths(_head()[CART], live) == [
        "spec.template.spec.containers[server].resources.limits.ephemeral-storage"
    ]


def test_field_left_by_an_older_sync_is_drift() -> None:
    # Owned by verdict-sync itself, but HEAD no longer sets it (commit not synced yet).
    live = _live()[CART]
    _container(live)["args"] = ["--old"]
    sync = next(m for m in live["metadata"]["managedFields"] if m["manager"] == "verdict-sync")
    sync["fieldsV1"]["f:spec"]["f:template"]["f:spec"]["f:containers"]['k:{"name":"server"}'][
        "f:args"
    ] = {}
    assert drift_paths(_head()[CART], live) == ["spec.template.spec.containers[server].args"]


def test_scaled_replicas_are_drift() -> None:
    live = _live()[CART]
    live["spec"]["replicas"] = 0
    _own(live, "kubectl", {"f:spec": {"f:replicas": {}}}, subresource="scale")
    assert drift_paths(_head()[CART], live) == ["spec.replicas"]


def test_added_container_is_drift() -> None:
    live = _live()[CART]
    live["spec"]["template"]["spec"]["containers"].append({"name": "sidecar", "image": "x"})
    _own(
        live,
        "kubectl-patch",
        {
            "f:spec": {
                "f:template": {
                    "f:spec": {
                        "f:containers": {
                            'k:{"name":"sidecar"}': {".": {}, "f:image": {}, "f:name": {}}
                        }
                    }
                }
            }
        },
    )
    assert drift_paths(_head()[CART], live) == ["spec.template.spec.containers[sidecar]"]


def test_extra_key_in_an_atomic_map_is_drift() -> None:
    # nodeSelector is atomic: one owner, recorded as a leaf. Git sets it, so ownership
    # alone can't see an added key inside it.
    head, live = _head()[CART], _live()[CART]
    head["spec"]["template"]["spec"]["nodeSelector"] = {"disk": "ssd"}
    live["spec"]["template"]["spec"]["nodeSelector"] = {"disk": "ssd", "extra": "1"}
    _own(live, "kubectl-patch", {"f:spec": {"f:template": {"f:spec": {"f:nodeSelector": {}}}}})
    assert drift_paths(head, live) == ["spec.template.spec.nodeSelector.extra"]


def test_extra_key_in_an_atomic_list_element_is_drift() -> None:
    head, live = _head()[CART], _live()[CART]
    head["spec"]["template"]["spec"]["tolerations"] = [{"key": "a", "operator": "Exists"}]
    live["spec"]["template"]["spec"]["tolerations"] = [
        {"key": "a", "operator": "Exists", "effect": "NoSchedule"}
    ]
    _own(live, "kubectl-patch", {"f:spec": {"f:template": {"f:spec": {"f:tolerations": {}}}}})
    assert drift_paths(head, live) == ["spec.template.spec.tolerations[0].effect"]


def test_status_managers_are_ignored() -> None:
    live = _live()[CART]
    _own(live, "someone", {"f:status": {"f:replicas": {}}}, subresource="status")
    assert drift_paths(_head()[CART], live) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda live: live["metadata"].pop("managedFields"),
        lambda live: live["metadata"].__setitem__("managedFields", []),
        lambda live: live["metadata"]["managedFields"][0].__setitem__("fieldsType", "Other"),
        lambda live: _own(live, "x", {"f:spec": {"z:odd": {}}}),
    ],
    ids=["no-managed-fields", "empty", "unknown-fields-type", "unknown-key"],
)
def test_unreadable_ownership_is_drift(mutate) -> None:
    live = _live()[CART]
    mutate(live)
    assert drift_paths(_head()[CART], live) != []


# --- ConfigMap drift -------------------------------------------------------------------


def test_configmap_changed_key_is_drift() -> None:
    live = _live()[FRONTEND_CM]
    live["data"]["AD_SERVICE_ADDR"] = "adservice:1"
    _own(live, "kubectl-patch", {"f:data": {"f:AD_SERVICE_ADDR": {}}})
    assert drift_paths(_head()[FRONTEND_CM], live) == ["data.AD_SERVICE_ADDR"]


def test_configmap_added_key_is_drift() -> None:
    live = _live()[FRONTEND_CM]
    live["data"]["NEW_KEY"] = "x"
    _own(live, "kubectl-patch", {"f:data": {"f:NEW_KEY": {}}})
    assert drift_paths(_head()[FRONTEND_CM], live) == ["data.NEW_KEY"]


def test_configmap_added_key_without_owner_is_drift() -> None:
    live = _live()[FRONTEND_CM]
    live["data"]["NEW_KEY"] = "x"
    assert drift_paths(_head()[FRONTEND_CM], live) == ["data.NEW_KEY"]


def test_configmap_removed_key_is_drift() -> None:
    live = _live()[FRONTEND_CM]
    del live["data"]["AD_SERVICE_ADDR"]
    _disown(live, "f:data", "f:AD_SERVICE_ADDR")
    assert drift_paths(_head()[FRONTEND_CM], live) == ["data.AD_SERVICE_ADDR"]


# --- check_drift: target plus the ConfigMaps it reads -----------------------------------


def _fetch_from(live: dict[ObjKey, dict[str, Any]]):
    return lambda key: copy.deepcopy(live.get(key))


def test_check_drift_clean() -> None:
    result = check_drift(FRONTEND, _head(), _fetch_from(_live()))
    assert result.ok and result.reason is None and result.paths == ()
    assert result.checked == (FRONTEND, FRONTEND_CM)


def test_check_drift_names_the_drifted_configmap() -> None:
    live = _live()
    live[FRONTEND_CM]["data"]["AD_SERVICE_ADDR"] = "adservice:1"
    result = check_drift(FRONTEND, _head(), _fetch_from(live))
    assert not result.ok
    assert result.reason == DRIFT_REASON.format(kind="ConfigMap", name="frontend-config")
    assert result.reason == (
        "not testable on a copy: live ConfigMap frontend-config differs from Git HEAD; "
        "the copy would test the Git version"
    )
    assert result.paths == ("ConfigMap boutique/frontend-config: data.AD_SERVICE_ADDR",)


def test_check_drift_reports_the_target_first() -> None:
    live = _live()
    _container(live[CART])["resources"]["limits"]["memory"] = "32Mi"
    live[CART_CM]["data"]["REDIS_ADDR"] = "elsewhere:6379"
    result = check_drift(CART, _head(), _fetch_from(live))
    assert "live Deployment cartservice differs" in (result.reason or "")
    assert len(result.paths) == 2


def test_check_drift_refuses_a_missing_live_object() -> None:
    live = _live()
    del live[CART_CM]
    result = check_drift(CART, _head(), _fetch_from(live))
    assert not result.ok
    assert result.reason == (
        "not testable on a copy: live ConfigMap cartservice-config can't be read (not found)"
    )


def test_check_drift_refuses_when_the_read_fails() -> None:
    def boom(key: ObjKey) -> dict[str, Any] | None:
        raise RuntimeError("connection refused")

    result = check_drift(CART, _head(), boom)
    assert not result.ok
    assert result.reason == "not testable on a copy: live Deployment cartservice can't be read"


def test_check_drift_refuses_a_configmap_missing_from_git() -> None:
    head = _head()
    del head[CART_CM]
    result = check_drift(CART, head, _fetch_from(_live()))
    assert not result.ok
    assert "ConfigMap cartservice-config" in (result.reason or "")


def test_check_drift_does_not_mutate_inputs() -> None:
    head, live = _head(), _live()
    before = (copy.deepcopy(head), copy.deepcopy(live))
    check_drift(CART, head, lambda key: live.get(key))
    assert (head, live) == before
