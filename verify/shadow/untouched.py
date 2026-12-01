"""Production-untouched check: a fix test must leave every production object as it was.

Take a `snapshot()` of the production objects before and after a test and
`compare_snapshots()`; any difference means the test touched production.

Objects that carry `metadata.generation` (Deployments, for example) are compared by
generation, which moves only on spec changes, so status churn during the test (a
crash-looping pod updating its Deployment's status) is not a false alarm. Objects without
a generation (ConfigMaps) are compared by resourceVersion; they have no status to churn.
The `verdict/commit` annotation that `make sync` stamps is compared for every object, and
so are `uid` (catches delete-and-recreate) and the labels and annotations (they never change
on status updates, and generation doesn't move when they change).

Reading the objects from the cluster belongs to the live half; this module is pure.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from verify.shadow.manifests import CLUSTER_SCOPED_KINDS, ObjKey

COMMIT_ANNOTATION = "verdict/commit"


@dataclass(frozen=True)
class ObjFingerprint:
    generation: int | None
    resource_version: str | None
    commit: str | None
    uid: str | None = None
    metadata_digest: str = ""


def _metadata_digest(meta: dict[str, Any]) -> str:
    annotations = {
        k: v for k, v in (meta.get("annotations") or {}).items() if k != COMMIT_ANNOTATION
    }
    canonical = json.dumps(
        {"labels": meta.get("labels") or {}, "annotations": annotations}, sort_keys=True
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def fingerprint(obj: dict[str, Any]) -> ObjFingerprint:
    meta = obj.get("metadata") or {}
    commit = (meta.get("annotations") or {}).get(COMMIT_ANNOTATION)
    generation = meta.get("generation")
    extra = {"uid": meta.get("uid"), "metadata_digest": _metadata_digest(meta)}
    if generation is not None:
        return ObjFingerprint(
            generation=int(generation), resource_version=None, commit=commit, **extra
        )
    return ObjFingerprint(
        generation=None, resource_version=meta.get("resourceVersion"), commit=commit, **extra
    )


def _key(obj: dict[str, Any]) -> ObjKey:
    kind = obj.get("kind")
    meta = obj.get("metadata") or {}
    if not kind or not meta.get("name"):
        raise ValueError("every object in a snapshot needs kind and metadata.name")
    namespace = "" if kind in CLUSTER_SCOPED_KINDS else str(meta.get("namespace") or "")
    return ObjKey(str(kind), namespace, str(meta["name"]))


def snapshot(objects: Iterable[dict[str, Any]]) -> dict[ObjKey, ObjFingerprint]:
    """Fingerprint each object (as returned by the API, with kind set)."""
    return {_key(obj): fingerprint(obj) for obj in objects}


def _describe(key: ObjKey, before: ObjFingerprint, after: ObjFingerprint) -> list[str]:
    where = f"{key.kind} {key.namespace}/{key.name}" if key.namespace else str(key)
    changes = []
    if before.generation != after.generation:
        changes.append(f"{where}: generation {before.generation} -> {after.generation}")
    if before.resource_version != after.resource_version:
        changes.append(
            f"{where}: resourceVersion {before.resource_version} -> {after.resource_version}"
        )
    if before.commit != after.commit:
        changes.append(f"{where}: {COMMIT_ANNOTATION} {before.commit} -> {after.commit}")
    if before.uid != after.uid:
        changes.append(f"{where}: uid {before.uid} -> {after.uid}")
    if before.metadata_digest != after.metadata_digest:
        changes.append(f"{where}: labels or annotations changed")
    return changes


def compare_snapshots(
    before: dict[ObjKey, ObjFingerprint], after: dict[ObjKey, ObjFingerprint]
) -> list[str]:
    """Plain-words differences, sorted; an empty list means production was untouched."""
    differences: list[str] = []
    for key in sorted(before.keys() | after.keys()):
        where = f"{key.kind} {key.namespace}/{key.name}" if key.namespace else str(key)
        if key not in after:
            differences.append(f"{where}: removed")
        elif key not in before:
            differences.append(f"{where}: added")
        else:
            differences.extend(_describe(key, before[key], after[key]))
    return differences
