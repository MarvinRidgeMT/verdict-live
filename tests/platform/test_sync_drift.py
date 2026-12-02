"""Unit tests for scripts/sync_drift.py: after make sync, fields that another field
manager owns and verdict-sync does not are live state Git cannot remove (drift)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sync_drift", ROOT / "scripts" / "sync_drift.py")
sync_drift = importlib.util.module_from_spec(_spec)
sys.modules["sync_drift"] = sync_drift  # dataclasses look the module up while loading
_spec.loader.exec_module(sync_drift)


def _env_fields(*names: str) -> dict:
    return {
        "f:spec": {
            "f:template": {
                "f:spec": {
                    "f:containers": {
                        'k:{"name":"server"}': {
                            ".": {},
                            "f:name": {},
                            "f:env": {
                                f'k:{{"name":"{n}"}}': {".": {}, "f:name": {}, "f:value": {}}
                                for n in names
                            },
                        }
                    }
                }
            }
        }
    }


def _entry(manager: str, fields: dict, operation: str = "Update", subresource: str = "") -> dict:
    entry = {"manager": manager, "operation": operation, "fieldsV1": fields}
    if subresource:
        entry["subresource"] = subresource
    return entry


def _deploy(*entries: dict) -> dict:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "frontend", "namespace": "boutique", "managedFields": list(entries)},
    }


SYNC = "verdict-sync"


def test_object_owned_only_by_sync_has_no_drift() -> None:
    obj = _deploy(_entry(SYNC, _env_fields("A"), operation="Apply"))
    assert sync_drift.find_drift(obj) == []


def test_fields_co_owned_with_sync_are_not_drift() -> None:
    obj = _deploy(
        _entry(SYNC, _env_fields("A", "B"), operation="Apply"),
        _entry("kubectl-replace", _env_fields("A", "B")),
    )
    assert sync_drift.find_drift(obj) == []


def test_field_removed_from_git_but_kept_by_another_manager_is_drift() -> None:
    # Git dropped env B; verdict-sync gave it up, kubectl-replace still owns it.
    obj = _deploy(
        _entry(SYNC, _env_fields("A"), operation="Apply"),
        _entry("kubectl-replace", _env_fields("A", "B")),
    )
    drift = sync_drift.find_drift(obj)
    assert [d.manager for d in drift] == ["kubectl-replace"]
    assert "spec.template.spec.containers[name=server].env[name=B]" in drift[0].paths
    assert not any("name=A" in p for p in drift[0].paths)


def test_system_managers_and_status_are_ignored() -> None:
    obj = _deploy(
        _entry(SYNC, _env_fields("A"), operation="Apply"),
        _entry(
            "kube-controller-manager",
            {"f:metadata": {"f:annotations": {"f:deployment.kubernetes.io/revision": {}}}},
        ),
        _entry("kube-controller-manager", {"f:status": {"f:replicas": {}}}, subresource="status"),
        _entry("kubectl-patch", {"f:status": {"f:replicas": {}}}, subresource="status"),
    )
    assert sync_drift.find_drift(obj) == []


def test_namespace_name_label_is_ignored_whoever_owns_it() -> None:
    entry = _entry("helm", {"f:metadata": {"f:labels": {"f:kubernetes.io/metadata.name": {}}}})
    ns = {"kind": "Namespace", "metadata": {"name": "monitoring", "managedFields": [entry]}}
    assert sync_drift.find_drift(ns) == []


def test_namespace_name_label_from_apiserver_is_ignored() -> None:
    ns = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": "boutique",
            "managedFields": [
                _entry(SYNC, {"f:metadata": {"f:annotations": {"f:verdict/commit": {}}}}, "Apply"),
                _entry(
                    "kube-apiserver",
                    {"f:metadata": {"f:labels": {"f:kubernetes.io/metadata.name": {}}}},
                ),
            ],
        },
    }
    assert sync_drift.find_drift(ns) == []


def test_field_added_by_hand_is_drift() -> None:
    obj = _deploy(
        _entry(SYNC, _env_fields("A"), operation="Apply"),
        _entry(
            "kubectl-rollout",
            {
                "f:spec": {
                    "f:template": {
                        "f:metadata": {"f:annotations": {"f:kubectl.kubernetes.io/restartedAt": {}}}
                    }
                }
            },
        ),
    )
    drift = sync_drift.find_drift(obj)
    assert drift[0].paths == [
        "spec.template.metadata.annotations[kubectl.kubernetes.io/restartedAt]"
    ]


def test_cli_fails_and_names_object_manager_and_field(tmp_path: Path) -> None:
    live = {
        "apiVersion": "v1",
        "kind": "List",
        "items": [
            _deploy(_entry(SYNC, _env_fields("A"), operation="Apply")),
            _deploy(
                _entry(SYNC, _env_fields("A"), operation="Apply"),
                _entry("kubectl-replace", _env_fields("A", "B")),
            ),
        ],
    }
    path = tmp_path / "live.json"
    path.write_text(json.dumps(live))
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_drift.py"), str(path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "boutique Deployment/frontend" in result.stdout
    assert "kubectl-replace" in result.stdout
    assert "env[name=B]" in result.stdout


def test_cli_passes_on_clean_objects(tmp_path: Path) -> None:
    path = tmp_path / "live.json"
    path.write_text(
        json.dumps(
            {"kind": "List", "items": [_deploy(_entry(SYNC, _env_fields("A"), operation="Apply"))]}
        )
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_drift.py"), str(path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_claiming_a_map_node_whose_children_sync_owns_is_not_drift() -> None:
    # kubectl-replace claims the valueFrom map itself ("."); verdict-sync owns its leaves.
    leaves = {"f:configMapKeyRef": {"f:key": {}, "f:name": {}}}

    def env(value_from: dict) -> dict:
        item = {'k:{"name":"A"}': {"f:valueFrom": value_from}}
        container = {'k:{"name":"server"}': {"f:env": item}}
        return {"f:spec": {"f:template": {"f:spec": {"f:containers": container}}}}

    obj = _deploy(
        _entry(SYNC, env(leaves), operation="Apply"),
        _entry("kubectl-replace", env({".": {}, **leaves})),
    )
    assert sync_drift.find_drift(obj) == []


def test_label_keys_are_bracketed() -> None:
    path = ("f:metadata", "f:labels", "f:name")
    assert sync_drift.format_path(path) == "metadata.labels[name]"
    dotted = ("f:metadata", "f:annotations", "f:kubectl.kubernetes.io/restartedAt")
    expected = "metadata.annotations[kubectl.kubernetes.io/restartedAt]"
    assert sync_drift.format_path(dotted) == expected


def test_repair_plan_converts_update_entry_then_releases_it() -> None:
    obj = _deploy(
        _entry(SYNC, _env_fields("A"), operation="Apply"),
        _entry("kubectl-replace", _env_fields("A", "B")),
    )
    obj["metadata"]["managedFields"][1]["time"] = "2026-12-01T00:00:00Z"
    plan = sync_drift.repair_plan(obj)
    assert plan is not None
    assert plan.manager == "kubectl-replace"
    # Guard on the manager at that index, then flip Update -> Apply.
    assert plan.patch == [
        {"op": "test", "path": "/metadata/managedFields/1/manager", "value": "kubectl-replace"},
        {"op": "test", "path": "/metadata/managedFields/1/operation", "value": "Update"},
        {"op": "replace", "path": "/metadata/managedFields/1/operation", "value": "Apply"},
    ]
    assert plan.release == {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "frontend", "namespace": "boutique"},
    }


def test_repair_plan_skips_patch_for_apply_entries_and_none_without_drift() -> None:
    obj = _deploy(
        _entry(SYNC, _env_fields("A"), operation="Apply"),
        _entry("someone-else", _env_fields("B"), operation="Apply"),
    )
    plan = sync_drift.repair_plan(obj)
    assert plan.manager == "someone-else" and plan.patch == []
    clean = _deploy(_entry(SYNC, _env_fields("A"), operation="Apply"))
    assert sync_drift.repair_plan(clean) is None


# --- value-aware: compare with what Git alone produces after API defaulting ---------


def _with_template(obj: dict, env: list[dict], **spec: object) -> dict:
    obj = json.loads(json.dumps(obj))
    obj["spec"] = {
        **spec,
        "template": {"spec": {"containers": [{"name": "server", "env": env}]}},
    }
    return obj


def _defaults_entry() -> dict:
    return _entry(
        "before-first-apply",
        {"f:spec": {"f:revisionHistoryLimit": {}, "f:template": {"f:spec": {"f:dnsPolicy": {}}}}},
    )


def test_defaulted_fields_equal_to_reference_are_not_drift() -> None:
    live = _with_template(
        _deploy(_entry(SYNC, _env_fields("A"), operation="Apply"), _defaults_entry()),
        [{"name": "A", "value": "1"}],
        revisionHistoryLimit=10,
    )
    live["spec"]["template"]["spec"]["dnsPolicy"] = "ClusterFirst"
    ref = json.loads(json.dumps(live))  # Git object after API defaulting: same values
    assert sync_drift.find_drift(live) != []  # ownership alone flags them
    assert sync_drift.find_drift(live, reference=ref) == []


def test_foreign_field_differing_from_reference_is_drift() -> None:
    live = _with_template(
        _deploy(_entry(SYNC, _env_fields("A"), operation="Apply"), _defaults_entry()),
        [{"name": "A", "value": "1"}],
        revisionHistoryLimit=3,
    )
    live["spec"]["template"]["spec"]["dnsPolicy"] = "ClusterFirst"
    ref = json.loads(json.dumps(live))
    ref["spec"]["revisionHistoryLimit"] = 10
    drift = sync_drift.find_drift(live, reference=ref)
    assert drift[0].paths == ["spec.revisionHistoryLimit"]


def test_list_item_missing_from_reference_is_drift() -> None:
    live = _with_template(
        _deploy(
            _entry(SYNC, _env_fields("A"), operation="Apply"),
            _entry("kubectl-replace", _env_fields("A", "B")),
        ),
        [{"name": "A", "value": "1"}, {"name": "B", "value": "1"}],
    )
    ref = _with_template(_deploy(), [{"name": "A", "value": "1"}])
    paths = sync_drift.find_drift(live, reference=ref)[0].paths
    assert "spec.template.spec.containers[name=server].env[name=B]" in paths


def test_allocated_and_controller_fields_are_ignored() -> None:
    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "frontend",
            "namespace": "boutique",
            "managedFields": [
                _entry(SYNC, {"f:spec": {"f:selector": {}}}, operation="Apply"),
                _entry(
                    "before-first-apply",
                    {
                        "f:metadata": {
                            "f:annotations": {"f:deployment.kubernetes.io/revision": {}}
                        },
                        "f:spec": {"f:clusterIP": {}, "f:clusterIPs": {}},
                    },
                ),
            ],
        },
    }
    assert sync_drift.find_drift(svc) == []


def test_resolve_follows_keys_items_sets_and_indexes() -> None:
    obj = {
        "spec": {
            "ports": [{"port": 80, "protocol": "TCP", "name": "http"}],
            "finalizers": ["a", "b"],
            "args": ["x", "y"],
        }
    }
    port = ("f:spec", "f:ports", 'k:{"port":80,"protocol":"TCP"}', "f:name")
    assert sync_drift.resolve(obj, port) == "http"
    assert sync_drift.resolve(obj, ("f:spec", "f:finalizers", 'v:"b"')) == "b"
    assert sync_drift.resolve(obj, ("f:spec", "f:args", "i:1")) == "y"
    assert sync_drift.resolve(obj, ("f:spec", "f:missing")) is sync_drift.MISSING


def test_reference_copies_are_renamed_and_matched_back() -> None:
    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "frontend-external", "namespace": "boutique"},
        "spec": {"type": "NodePort", "ports": [{"port": 80, "nodePort": 30080}]},
    }
    copies = sync_drift.reference_copies([svc])
    assert copies[0]["metadata"]["name"] != "frontend-external"
    assert "nodePort" not in copies[0]["spec"]["ports"][0]  # avoids a port clash
    assert svc["spec"]["ports"][0]["nodePort"] == 30080  # original untouched
    back = sync_drift.index_references(copies)
    assert back[("Service", "boutique", "frontend-external")] is copies[0]


def test_find_drift_signature_is_stable_for_verify() -> None:
    # verify/drift.py (P3) calls find_drift(obj, reference); change only together.
    import inspect

    params = list(inspect.signature(sync_drift.find_drift).parameters.values())
    assert [p.name for p in params] == ["obj", "reference"]
    assert params[1].default is None
