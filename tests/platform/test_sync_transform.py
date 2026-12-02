"""Unit tests for scripts/sync_transform.py (what make sync does to the built manifests)."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "sync_transform", ROOT / "scripts" / "sync_transform.py"
)
sync_transform = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync_transform)

HASH_KEY = sync_transform.CONFIG_HASH_ANNOTATION


def _cm(name: str, data: dict, ns: str = "boutique") -> dict:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": ns},
        "data": data,
    }


def _deploy(name: str, env_cm: str | None = None, ns: str = "boutique") -> dict:
    container = {"name": "server", "image": "x:1.0"}
    if env_cm:
        container["env"] = [
            {"name": "A", "valueFrom": {"configMapKeyRef": {"name": env_cm, "key": "A"}}}
        ]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ns},
        "spec": {
            "template": {"metadata": {"labels": {"app": name}}, "spec": {"containers": [container]}}
        },
    }


def _hash(docs: list[dict], name: str) -> str | None:
    for d in docs:
        if d["kind"] == "Deployment" and d["metadata"]["name"] == name:
            return (d["spec"]["template"]["metadata"].get("annotations") or {}).get(HASH_KEY)
    raise AssertionError(name)


def test_config_hash_added_only_to_pods_that_read_a_configmap() -> None:
    docs = sync_transform.add_config_hashes(
        [_cm("c", {"A": "1"}), _deploy("uses", "c"), _deploy("plain")]
    )
    assert _hash(docs, "uses")
    assert _hash(docs, "plain") is None


def test_config_hash_changes_with_configmap_data_and_only_then() -> None:
    base = [_cm("c", {"A": "1"}), _deploy("uses", "c")]
    h1 = _hash(sync_transform.add_config_hashes(copy.deepcopy(base)), "uses")
    h1_again = _hash(sync_transform.add_config_hashes(copy.deepcopy(base)), "uses")
    changed = [_cm("c", {"A": "2"}), _deploy("uses", "c")]
    h2 = _hash(sync_transform.add_config_hashes(changed), "uses")
    assert h1 == h1_again
    assert h1 != h2


def test_config_hash_ignores_configmaps_in_other_namespaces() -> None:
    docs = [_cm("c", {"A": "1"}, ns="other"), _deploy("uses", "c")]
    assert _hash(sync_transform.add_config_hashes(docs), "uses") is None


def test_envfrom_and_volume_references_count() -> None:
    d1 = _deploy("envfrom")
    d1["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [{"configMapRef": {"name": "c"}}]
    d2 = _deploy("vol")
    d2["spec"]["template"]["spec"]["volumes"] = [{"name": "v", "configMap": {"name": "c"}}]
    docs = sync_transform.add_config_hashes([_cm("c", {"A": "1"}), d1, d2])
    assert _hash(docs, "envfrom") and _hash(docs, "vol")


def test_split_puts_namespaces_first() -> None:
    ns = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "boutique"}}
    namespaces, rest = sync_transform.split_namespaces([_deploy("a"), ns])
    assert namespaces == [ns]
    assert [d["kind"] for d in rest] == ["Deployment"]
