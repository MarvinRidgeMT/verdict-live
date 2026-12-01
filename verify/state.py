"""Object state helpers shared by apply-and-check and undo: capture live objects, compare
them ignoring bookkeeping fields, and compute per-object deltas between two commits."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from verify.config import COMMIT_ANNOTATION
from verify.gitops import ObjKey, render
from verify.kube import KubeReader, get_object
from verify.smp import apply_delta, delta

# Annotations the API server or sync rewrites on their own; never part of "state".
NOISY_ANNOTATIONS = frozenset(
    {
        COMMIT_ANNOTATION,
        "deployment.kubernetes.io/revision",
        "kubectl.kubernetes.io/last-applied-configuration",
    }
)
STATE_FIELDS = ("spec", "data", "binaryData")


def key_str(key: ObjKey) -> str:
    return "/".join(key)


def key_from_str(text: str) -> ObjKey:
    kind, namespace, name = text.split("/", 2)
    return (kind, namespace, name)


def normalized(obj: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of an object a fix can change: labels, annotations (minus bookkeeping),
    spec / data."""
    if obj is None:
        return None
    meta = obj.get("metadata", {})
    annotations = {
        k: v for k, v in (meta.get("annotations") or {}).items() if k not in NOISY_ANNOTATIONS
    }
    out: dict[str, Any] = {"labels": dict(meta.get("labels") or {}), "annotations": annotations}
    for name in STATE_FIELDS:
        if name in obj:
            out[name] = copy.deepcopy(obj[name])
    return out


def capture(kube: KubeReader, keys: list[ObjKey]) -> dict[str, dict[str, Any] | None]:
    return {key_str(k): get_object(kube, k[0], k[1], k[2]) for k in keys}


def diff_against(kube: KubeReader, expected: dict[str, dict[str, Any] | None]) -> list[str]:
    """Keys whose live state differs from `expected` (as captured by `capture`)."""
    diffs = []
    for text, obj in expected.items():
        k = key_from_str(text)
        if normalized(get_object(kube, k[0], k[1], k[2])) != normalized(obj):
            diffs.append(text)
    return diffs


def object_deltas(repo: Path, old_ref: str, new_ref: str) -> list[tuple[ObjKey, dict[str, Any]]]:
    """Per-object strategic merge patches that take the rendered tree at `old_ref` to the
    one at `new_ref`. Objects added or removed between them are an error: fixes never
    create or delete."""
    old = render(repo, old_ref).objects
    new = render(repo, new_ref).objects
    if old.keys() != new.keys():
        added = sorted(new.keys() - old.keys())
        removed = sorted(old.keys() - new.keys())
        raise ValueError(f"objects added {added} or removed {removed} between commits")
    return [(k, d) for k in sorted(new) if (d := delta(old[k], new[k]))]


def stamped(patch: dict[str, Any], commit: str) -> dict[str, Any]:
    """Add the verdict/commit stamp sync uses, so the live object says which commit set it."""
    stamp = {"metadata": {"annotations": {COMMIT_ANNOTATION: commit}}}
    return apply_delta(patch, stamp) if patch.get("metadata") else {**patch, **stamp}


def already_at(live: dict[str, Any] | None, patch: dict[str, Any]) -> bool:
    """True if applying `patch` would not change `live`'s state."""
    if live is None:
        return False
    return normalized(apply_delta(live, patch)) == normalized(live)
