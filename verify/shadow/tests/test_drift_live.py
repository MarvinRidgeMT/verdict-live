"""Live, read-only: the drift check finds nothing on objects only `make sync` has written.

This is the false-positive check against the real API server: its defaults and quantity
normalization must not look like drift. Each object is compared with the Git version
named by its own `verdict/commit` stamp, so a sync from another commit doesn't count.
Objects another writer touched (injected faults, undo tests) are skipped: on a shared
cluster they may hold real drift. Run with `make test-live`.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from verify.shadow.drift import ADMIN_CONTEXT, IGNORED_SUBRESOURCES, drift_paths, kubectl_fetch
from verify.shadow.manifests import ObjKey, parse_objects, read_tree
from verify.shadow.patchfile import PatchRejected

REPO = Path(__file__).resolve().parents[3]
NAMESPACE = "boutique"
SYNC_ONLY_WRITERS = {"verdict-sync", "kubectl-rollout"}
MIN_CHECKED = 5


def _names(kind: str) -> list[str]:
    out = subprocess.run(
        ["kubectl", "--context", ADMIN_CONTEXT, "-n", NAMESPACE, "get", kind, "-o", "json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return [item["metadata"]["name"] for item in json.loads(out)["items"]]


def _writers(live: dict[str, Any]) -> set[str]:
    return {
        m["manager"]
        for m in live["metadata"].get("managedFields") or []
        if m.get("subresource") not in IGNORED_SUBRESOURCES
    }


@pytest.mark.live
def test_sync_only_objects_show_no_drift(kind_cluster: None) -> None:
    fetch = kubectl_fetch()
    trees: dict[str, dict[ObjKey, dict[str, Any]] | None] = {}
    checked, problems = [], {}
    for kind, resource in (("Deployment", "deployment"), ("ConfigMap", "configmap")):
        for name in _names(resource):
            key = ObjKey(kind, NAMESPACE, name)
            live = fetch(key)
            stamp = ((live or {}).get("metadata", {}).get("annotations") or {}).get(
                "verdict/commit"
            )
            if live is None or not stamp or not _writers(live) <= SYNC_ONLY_WRITERS:
                continue
            if stamp not in trees:
                try:
                    trees[stamp] = parse_objects(read_tree(REPO, stamp))
                except PatchRejected:
                    trees[stamp] = None  # stamp from a commit this clone doesn't have
            git = (trees[stamp] or {}).get(key)
            if git is None:
                continue
            checked.append(key)
            found = drift_paths(git, live)
            if found:
                problems[str(key)] = found
    assert problems == {}
    assert len(checked) >= MIN_CHECKED, f"only {len(checked)} sync-only objects to check"
