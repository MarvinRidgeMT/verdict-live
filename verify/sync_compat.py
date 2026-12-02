"""What `make sync` actually applies, so verify compares against the same thing.

P1's sync (platform/sync.sh) builds platform/manifests with kustomize and then runs
`scripts/sync_transform.add_config_hashes`: every workload that reads a ConfigMap gets a
`verdict/config-hash` pod-template annotation, a hash of that ConfigMap's data, so a
committed ConfigMap change restarts exactly its readers. Git alone never contains that
annotation; drift checks, fix deltas and undo must all see it, or they would report false
drift and ConfigMap fixes would never reach running pods.

When P1's module is on disk we use it (one implementation); until it is merged, the
fallback below is a copy of the same algorithm, pinned by a test.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

from verify.config import REPO_ROOT, manifests_repo

CONFIG_HASH_ANNOTATION = "verdict/config-hash"
WORKLOAD_KINDS = ("Deployment", "StatefulSet", "DaemonSet")
Docs = list[dict[str, Any]]


@cache
def _upstream() -> Callable[[Docs], Docs] | None:
    for root in (REPO_ROOT, manifests_repo()):
        path = root / "scripts" / "sync_transform.py"
        if path.exists():
            spec = importlib.util.spec_from_file_location("_verdict_sync_transform", path)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module.add_config_hashes
    return None


def _configmap_refs(pod_spec: dict[str, Any]) -> Iterator[str]:
    for c in (pod_spec.get("initContainers") or []) + (pod_spec.get("containers") or []):
        for env in c.get("env") or []:
            ref = (env.get("valueFrom") or {}).get("configMapKeyRef")
            if ref:
                yield ref["name"]
        for src in c.get("envFrom") or []:
            if "configMapRef" in src:
                yield src["configMapRef"]["name"]
    for vol in pod_spec.get("volumes") or []:
        if "configMap" in vol:
            yield vol["configMap"]["name"]


def add_config_hashes_fallback(docs: Docs) -> Docs:
    """Same output as P1's scripts/sync_transform.add_config_hashes."""
    configmaps = {
        (d["metadata"].get("namespace"), d["metadata"]["name"]): {
            "data": d.get("data") or {},
            "binaryData": d.get("binaryData") or {},
        }
        for d in docs
        if d["kind"] == "ConfigMap"
    }
    out = []
    for doc in docs:
        if doc["kind"] not in WORKLOAD_KINDS:
            out.append(doc)
            continue
        ns = doc["metadata"].get("namespace")
        template = doc["spec"]["template"]
        names = sorted({n for n in _configmap_refs(template["spec"]) if (ns, n) in configmaps})
        if not names:
            out.append(doc)
            continue
        payload = json.dumps([[n, configmaps[(ns, n)]] for n in names], sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        new_meta = {
            **template.get("metadata", {}),
            "annotations": {
                **(template.get("metadata", {}).get("annotations") or {}),
                CONFIG_HASH_ANNOTATION: digest,
            },
        }
        out.append({**doc, "spec": {**doc["spec"], "template": {**template, "metadata": new_meta}}})
    return out


def sync_transform(docs: Docs) -> Docs:
    upstream = _upstream()
    return upstream(docs) if upstream else add_config_hashes_fallback(docs)


def upstream_path() -> Path | None:
    for root in (REPO_ROOT, manifests_repo()):
        path = root / "scripts" / "sync_transform.py"
        if path.exists():
            return path
    return None
