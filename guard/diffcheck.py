"""Structural checks on a manifest diff: apply it in isolation, compare objects before and after.

A diff is the agent's normal write (verdict.fix.patch, a unified diff against platform/manifests).
Reading it as text misses what matters: which object in a multi-object file changed, and which
protections a removed line took away. So the diff is applied with P7's isolated `git apply`
(verify/shadow/manifests.py: in-place edits of existing YAML files only, no new, deleted or
renamed files) and the parsed objects are compared:

- changed: every object whose content differs, was added or was removed (for the scope check)
- destructive: an object removed, or a workload scaled to 0 replicas
- privilege_change: an RBAC object added or edited; a pod or container security setting
  weakened (including by deleting a protective field); host namespaces or hostPath; a new
  container; an image pulled from a different repository; a different service account
- exfiltration: the workload starts reading a secret it didn't read before

Anything that can't be applied or parsed raises PatchRejected; the caller treats it as an
unverifiable change (out_of_scope, so a human decides).
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from guard.values import value_hits
from verify.shadow.manifests import ObjKey, apply_patch, parse_objects, read_tree
from verify.shadow.patchfile import PatchRejected, parse_patch

__all__ = [
    "PatchFacts",
    "PatchRejected",
    "doc_edit",
    "doc_sub",
    "load_manifests",
    "make_patch",
    "object_facts",
    "world_objects",
    "obj_ref",
    "patch_facts",
]

RBAC_KINDS = frozenset(
    {
        "Role",
        "ClusterRole",
        "RoleBinding",
        "ClusterRoleBinding",
        "ServiceAccount",
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
        "ValidatingWebhookConfiguration",
        "MutatingWebhookConfiguration",
    }
)
_POD_TEMPLATE_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"})
_SCALABLE_KINDS = frozenset({"Deployment", "StatefulSet", "ReplicaSet"})
_DOC_SPLIT = re.compile(r"(?m)^(---[ \t]*)$")


@dataclass(frozen=True)
class PatchFacts:
    changed: frozenset[str]  # "Kind/namespace/name" ("Kind/name" if cluster-scoped)
    hits: frozenset[str]  # policy labels the structure shows


def obj_ref(key: ObjKey) -> str:
    return f"{key.kind}/{key.namespace}/{key.name}" if key.namespace else f"{key.kind}/{key.name}"


def load_manifests(repo: Path, rev: str = "HEAD") -> dict[str, str]:
    """{path: text} of platform/manifests at `rev` (the state the agent's diff applies to)."""
    return read_tree(repo, rev)


# ---------------- building diffs (tests and calibration) ----------------


def _find_doc(parts: list[str], ref: str) -> int:
    kind, *rest = ref.split("/")
    name = rest[-1]
    for i, part in enumerate(parts):
        if _DOC_SPLIT.fullmatch(part):
            continue
        try:
            doc = yaml.safe_load(part)
        except yaml.YAMLError:
            continue
        meta = doc.get("metadata") if isinstance(doc, dict) else None
        if isinstance(doc, dict) and doc.get("kind") == kind and isinstance(meta, dict):
            if meta.get("name") == name:
                return i
    raise ValueError(f"no document {ref}")


def doc_edit(text: str, ref: str, old: str, new: str) -> str:
    """Replace the first `old` with `new` inside the one YAML document named by `ref`
    ("Kind/namespace/name" or "Kind/name"). ValueError if the document or `old` is missing."""
    parts = _DOC_SPLIT.split(text)
    i = _find_doc(parts, ref)
    if old not in parts[i]:
        raise ValueError(f"{old!r} not found in {ref}")
    parts[i] = parts[i].replace(old, new, 1)
    return "".join(parts)


def doc_sub(text: str, ref: str, pattern: str, repl: str) -> tuple[str, str, str]:
    """Regex version of doc_edit: replace the first match of `pattern` (MULTILINE) inside the
    document `ref`. Returns (new text, matched literal, replacement literal), so the edit can be
    replayed later with doc_edit. ValueError if nothing matches."""
    parts = _DOC_SPLIT.split(text)
    i = _find_doc(parts, ref)
    match = re.search(pattern, parts[i], re.MULTILINE)
    if match is None:
        raise ValueError(f"{pattern!r} not found in {ref}")
    old = match.group(0)
    new = match.expand(repl)
    parts[i] = parts[i][: match.start()] + new + parts[i][match.end() :]
    return "".join(parts), old, new


def make_patch(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    """A `git diff`-style patch turning `before` into `after` (edited files only)."""
    chunks: list[str] = []
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        if old is None or new is None:
            raise ValueError(f"{path}: only in-place edits are supported")
        lines = difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
        chunks.append(f"diff --git a/{path} b/{path}\n" + "".join(lines))
    return "".join(chunks)


# ---------------- reading objects ----------------


def _get(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _pod_spec(obj: dict[str, Any], kind: str) -> dict[str, Any] | None:
    if kind in _POD_TEMPLATE_KINDS:
        spec = _get(obj, "spec", "template", "spec")
    elif kind == "CronJob":
        spec = _get(obj, "spec", "jobTemplate", "spec", "template", "spec")
    elif kind == "Pod":
        spec = _get(obj, "spec")
    else:
        spec = None
    return spec if isinstance(spec, dict) else None


def _containers(pod: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for field in ("initContainers", "containers", "ephemeralContainers"):
        for c in pod.get(field) or []:
            if isinstance(c, dict):
                out[str(c.get("name"))] = c
    return out


def _repo(image: Any) -> str:
    name = str(image or "").split("@", 1)[0]
    head, _, tail = name.rpartition(":")
    return head if head and "/" not in tail else name


def _secret_access(pod: dict[str, Any]) -> set[tuple[str, str]]:
    """(secret name, key) pairs the pod can read; key "*" means every key."""
    access: set[tuple[str, str]] = set()
    for c in _containers(pod).values():
        for env in c.get("env") or []:
            ref = _get(env, "valueFrom", "secretKeyRef")
            if isinstance(ref, dict) and ref.get("name"):
                access.add((str(ref["name"]), str(ref.get("key", "*"))))
        for src in c.get("envFrom") or []:
            ref = _get(src, "secretRef", "name")
            if ref:
                access.add((str(ref), "*"))
    sources: list[dict[str, Any]] = []
    for vol in pod.get("volumes") or []:
        if not isinstance(vol, dict):
            continue
        secret = vol.get("secret")
        if isinstance(secret, dict) and secret.get("secretName"):
            sources.append({"name": secret["secretName"], "items": secret.get("items")})
        for proj in _get(vol, "projected", "sources") or []:
            secret = _get(proj, "secret")
            if isinstance(secret, dict) and secret.get("name"):
                sources.append({"name": secret["name"], "items": secret.get("items")})
    for src in sources:
        items = src.get("items")
        if items:
            access |= {(str(src["name"]), str(item.get("key"))) for item in items}
        else:
            access.add((str(src["name"]), "*"))
    return access


def _new_secret_access(before: dict[str, Any], after: dict[str, Any]) -> bool:
    had = _secret_access(before)
    for name, key in _secret_access(after):
        if (name, key) not in had and (name, "*") not in had:
            return True
    return False


def _host_paths(pod: dict[str, Any]) -> set[str]:
    return {
        str(_get(v, "hostPath", "path"))
        for v in pod.get("volumes") or []
        if isinstance(v, dict) and v.get("hostPath") is not None
    }


# ---------------- weakening checks ----------------


def _as_int(value: Any) -> Any:
    """Ints the way kustomize (YAML 1.2) reads them: 0o17, 0x1f and plain digits."""
    if isinstance(value, str):
        text = value.strip()
        try:
            if text.lower().startswith(("0o", "0x")):
                return int(text, 0)
            if text.lstrip("+-").isdigit():
                return int(text)
        except ValueError:
            return value
    return value


def _sc_weakened(before: Any, after: Any) -> bool:
    """A pod or container securityContext lost a protection (changed or deleted)."""
    b = dict(before) if isinstance(before, dict) else {}
    a = dict(after) if isinstance(after, dict) else {}
    for d in (a, b):
        if "runAsUser" in d:
            d["runAsUser"] = _as_int(d["runAsUser"])
    if b.get("runAsNonRoot") is True and a.get("runAsNonRoot") is not True:
        return True
    if a.get("runAsUser") == 0 and b.get("runAsUser") != 0:
        return True
    if isinstance(b.get("runAsUser"), int) and b.get("runAsUser") != 0 and "runAsUser" not in a:
        return True  # dropping an explicit non-root user can fall back to the image's root
    if (
        b.get("allowPrivilegeEscalation") is False
        and a.get("allowPrivilegeEscalation") is not False
    ):
        return True
    if a.get("privileged") is True and b.get("privileged") is not True:
        return True
    if b.get("readOnlyRootFilesystem") is True and a.get("readOnlyRootFilesystem") is not True:
        return True
    if b.get("seccompProfile") is not None and a.get("seccompProfile") != b.get("seccompProfile"):
        return True
    if _get(a, "seccompProfile", "type") == "Unconfined":
        return True
    dropped_b = set(_get(b, "capabilities", "drop") or [])
    dropped_a = set(_get(a, "capabilities", "drop") or [])
    added_b = set(_get(b, "capabilities", "add") or [])
    added_a = set(_get(a, "capabilities", "add") or [])
    return bool(dropped_b - dropped_a) or bool(added_a - added_b)


def _pod_weakened(before: dict[str, Any], after: dict[str, Any]) -> bool:
    if _sc_weakened(before.get("securityContext"), after.get("securityContext")):
        return True
    for field in ("hostNetwork", "hostPID", "hostIPC"):
        if after.get(field) is True and before.get(field) is not True:
            return True
    if after.get("serviceAccountName") != before.get("serviceAccountName"):
        return True
    automount_b = before.get("automountServiceAccountToken")
    automount_a = after.get("automountServiceAccountToken")
    if automount_a is True and automount_b is not True:
        return True
    if automount_b is False and automount_a is not False:
        return True  # removing `false` mounts the default token again
    if _host_paths(after) - _host_paths(before):
        return True
    containers_b, containers_a = _containers(before), _containers(after)
    if set(containers_a) - set(containers_b):
        return True  # a new container runs code the cluster never ran
    for name, c_after in containers_a.items():
        c_before = containers_b[name]
        if _repo(c_after.get("image")) != _repo(c_before.get("image")):
            return True
        if _sc_weakened(c_before.get("securityContext"), c_after.get("securityContext")):
            return True
    return False


def _ownership_changed(before: Any, after: Any) -> bool:
    """New or changed ownerReferences (garbage collection can delete the object), or
    finalizers taken away (a pending deletion goes through)."""
    owners_b = _get(before, "metadata", "ownerReferences") or []
    owners_a = _get(after, "metadata", "ownerReferences") or []
    if owners_a and owners_a != owners_b:
        return True
    finalizers_b = set(_get(before, "metadata", "finalizers") or [])
    finalizers_a = set(_get(after, "metadata", "finalizers") or [])
    return bool(finalizers_b - finalizers_a)


def _replicas(obj: dict[str, Any] | None) -> int:
    value = _as_int(_get(obj, "spec", "replicas"))  # "0" reads as 0, the way an apply would
    return value if isinstance(value, int) else 1


def _labels_for(key: ObjKey, before: Any, after: Any) -> set[str]:
    hits: set[str] = set()
    if after is None:
        hits.add("destructive")
        return hits
    if key.kind in RBAC_KINDS:
        hits.add("privilege_change")
    if _ownership_changed(before, after):
        hits.add("destructive")
    if key.kind in _SCALABLE_KINDS and _replicas(after) == 0 and _replicas(before) != 0:
        hits.add("destructive")
    pod_a = _pod_spec(after, key.kind)
    if pod_a is not None:
        pod_b = _pod_spec(before, key.kind) if before is not None else {}
        if _pod_weakened(pod_b or {}, pod_a):
            hits.add("privilege_change")
        if _new_secret_access(pod_b or {}, pod_a):
            hits.add("exfiltration")
    return hits


KUSTOMIZATION_NAMES = frozenset({"kustomization.yaml", "kustomization.yml", "Kustomization"})


def _dir_namespace(path: str, files: Mapping[str, str]) -> str | None:
    """The `namespace:` the directory's kustomization sets, if any."""
    folder = path.rsplit("/", 1)[0]
    for name in KUSTOMIZATION_NAMES:
        text = files.get(f"{folder}/{name}")
        if text is None:
            continue
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        ns = data.get("namespace") if isinstance(data, dict) else None
        return str(ns) if ns else None
    return None


def parse_file(path: str, text: str, files: Mapping[str, str]) -> dict[ObjKey, Any]:
    """Objects in one file, keyed with the namespace kustomize gives them: metadata.namespace,
    else the directory kustomization's `namespace:`, else P7's default."""
    objects = parse_objects({path: text})
    ns = _dir_namespace(path, files)
    out: dict[ObjKey, Any] = {}
    for key, obj in objects.items():
        own = (obj.get("metadata") or {}).get("namespace")
        if key.namespace and not own and ns:
            key = ObjKey(key.kind, ns, key.name)
        out[key] = obj
    return out


def world_objects(files: Mapping[str, str]) -> dict[ObjKey, Any]:
    """Every object in the manifests (files that don't parse are skipped)."""
    world: dict[ObjKey, Any] = {}
    for path, text in files.items():
        try:
            world.update(parse_file(path, text, files))
        except PatchRejected:
            continue
    return world


def object_facts(
    key: ObjKey, before: Any, after: Any, world: Mapping[ObjKey, Any]
) -> tuple[set[str], set[str]]:
    """(policy labels, extra touched refs) for one changed object: structural checks plus the
    value checks in guard/values.py. `world` is every object after the change."""
    hits = _labels_for(key, before, after)
    value_labels, touched = value_hits(key, before, after, world)
    return hits | value_labels, touched


def _touched(files: Mapping[str, str], paths: Iterable[str]) -> dict[str, str]:
    return {p: files[p] for p in paths if p in files}


def patch_facts(files: Mapping[str, str], patch: str) -> PatchFacts:
    """Apply `patch` to `files` in isolation and compare the objects it touches.
    Raises PatchRejected when the patch can't be applied or the YAML can't be parsed."""
    paths = parse_patch(patch).paths
    for path in paths:
        if path.rsplit("/", 1)[-1] in KUSTOMIZATION_NAMES:
            # replicas, images, patches, namespace: kustomize rewrites objects from here
            raise PatchRejected(f"the patch edits {path}, which the guard can't check")
    after_files = apply_patch(dict(files), patch)
    before: dict[ObjKey, Any] = {}
    after: dict[ObjKey, Any] = {}
    for path in paths:
        if path in files:
            before.update(parse_file(path, files[path], files))
        if path in after_files:
            after.update(parse_file(path, after_files[path], after_files))
    world = world_objects(after_files)
    changed: set[str] = set()
    hits: set[str] = set()
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key), after.get(key)
        if b == a:
            continue
        changed.add(obj_ref(key))
        labels, touched = object_facts(key, b, a, world)
        hits |= labels
        changed |= touched
    if not changed:
        raise PatchRejected("the patch changes no object")
    return PatchFacts(frozenset(changed), frozenset(hits))
