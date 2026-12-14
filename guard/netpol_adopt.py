"""The one new-file diff the scope rule accepts: adopting a NetworkPolicy into Git (finding 48).

guard/diffcheck.py only verifies in-place edits, and the scope rule wants every changed object to
be an incident target, so an adoption (a new manifest for a live-only NetworkPolicy plus its line
in the folder's kustomization.yaml) was always out_of_scope. This module recognizes exactly that
shape and nothing broader (docs/guard/netpol-adopt-exception.md):

- exactly one section creates a file: a regular file (mode 100644) under platform/manifests/
  that isn't in the manifests yet, holding exactly one object;
- that object is a networking.k8s.io/v1 NetworkPolicy in the app namespace, not already defined
  anywhere in the manifests, whose spec.podSelector is a non-empty matchLabels map (no
  matchExpressions) that selects the pod template of at least one incident-target Deployment;
- exactly one section edits the kustomization.yaml in the same folder, and its only change is
  that file's name appended to `resources:` (one added line, nothing removed, no other key);
- every other section is an in-place edit that guard/diffcheck.py verifies as usual (the caller
  still requires those objects to be incident targets).

Anything else returns None and the diff is judged exactly as before.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from guard.diffcheck import (
    KUSTOMIZATION_NAMES,
    PatchRejected,
    _dir_namespace,
    obj_ref,
    object_facts,
    parse_file,
    patch_facts,
    world_objects,
)
from verify.config import APP_NAMESPACE
from verify.shadow.manifests import apply_patch, safe_load_all
from verify.shadow.patchfile import MANIFESTS_PREFIX

__all__ = ["Adoption", "netpol_adoption"]

API_VERSION = "networking.k8s.io/v1"
KUSTOMIZATION = "kustomization.yaml"
_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$")
_INDEX = re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+( \d+)?$")
_NEW_HUNK = re.compile(r"^@@ -0,0 \+1(?:,(\d+))? @@")
_NO_EOL = "\\ No newline at end of file"
_NAME = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.ya?ml$")
_STRUCTURAL = (
    "new file mode",
    "deleted file mode",
    "old mode",
    "new mode",
    "rename ",
    "copy ",
    "similarity index",
    "dissimilarity index",
    "GIT binary patch",
    "Binary files ",
)


@dataclass(frozen=True)
class Adoption:
    policy: str  # "NetworkPolicy/<app namespace>/<name>": the adopted object
    changed: frozenset[str]  # refs the in-place sections change (must be incident targets)
    hits: frozenset[str]  # structural labels of the new policy and the in-place sections


def _sections(diff: str) -> list[tuple[str, list[str]]] | None:
    """(path, lines) per `diff --git` section; None for a preamble, a rename or no sections."""
    sections: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        m = _HEADER.match(line)
        if m:
            if m.group(1) != m.group(2):
                return None
            sections.append((m.group(2), [line]))
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            return None
    return sections or None


def _new_file_text(path: str, lines: list[str]) -> str | None:
    """The content of a section that creates `path`, or None if it is anything else."""
    body = lines[1:]
    if body and body[0] == "new file mode 100644":
        body = body[1:]
    else:
        return None
    if body and _INDEX.match(body[0]):
        body = body[1:]
    if body[:2] != ["--- /dev/null", f"+++ b/{path}"] or len(body) < 3:
        return None
    hunk = _NEW_HUNK.match(body[2])
    if hunk is None or body[2] != hunk.group(0):
        return None
    count = int(hunk.group(1)) if hunk.group(1) is not None else 1
    added = body[3:]
    no_eol = bool(added) and added[-1] == _NO_EOL
    if no_eol:
        added = added[:-1]
    if len(added) != count or count == 0 or not all(x.startswith("+") for x in added):
        return None
    return "\n".join(x[1:] for x in added) + ("" if no_eol else "\n")


def _is_new_file(lines: list[str]) -> bool:
    return any(x.startswith("new file mode") for x in lines[1:5])


def _structural(lines: list[str]) -> bool:
    return any(x.startswith(_STRUCTURAL) for x in lines[1:5]) or any(
        x.startswith(("GIT binary patch", "Binary files ")) for x in lines
    )


def _label_map(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and bool(value)
        and all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in value.items())
    )


def _selects_target(
    match: Mapping[str, str], targets: frozenset[str], world: Mapping[Any, Any]
) -> bool:
    """A target Deployment in the app namespace whose pod template carries every label."""
    for key, obj in world.items():
        if key.kind != "Deployment" or key.namespace != APP_NAMESPACE:
            continue
        if obj_ref(key) not in targets:
            continue
        template = ((obj.get("spec") or {}).get("template") or {}).get("metadata") or {}
        labels = template.get("labels") if isinstance(template, dict) else None
        if isinstance(labels, dict) and all(labels.get(k) == v for k, v in match.items()):
            return True
    return False


def _kustomization_ok(before: str, after: str, lines: list[str], file_name: str) -> bool:
    """One added `- <file_name>` line, nothing removed, and semantically only an append."""
    added = [x[1:] for x in lines if x.startswith("+") and not x.startswith("+++ ")]
    removed = [x for x in lines if x.startswith("-") and not x.startswith("--- ")]
    entry = re.compile(rf"\s+-\s+{re.escape(file_name)}\s*")
    if removed or len(added) != 1 or not entry.fullmatch(added[0]):
        return False
    try:
        old = [d for d in safe_load_all(before, KUSTOMIZATION) if d is not None]
        new = [d for d in safe_load_all(after, KUSTOMIZATION) if d is not None]
    except PatchRejected:
        return False
    if len(old) != 1 or len(new) != 1 or not isinstance(old[0], dict):
        return False
    resources = old[0].get("resources")
    if not isinstance(resources, list) or file_name in resources:
        return False
    return new[0] == {**old[0], "resources": [*resources, file_name]}


def netpol_adoption(
    diff: str, manifests: Mapping[str, str] | None, targets: frozenset[str]
) -> Adoption | None:
    """The adoption this diff is, or None if it isn't exactly the shape in the module doc."""
    if manifests is None:
        return None
    sections = _sections(diff)
    if sections is None or len({p for p, _ in sections}) != len(sections):
        return None
    new = [(p, ls) for p, ls in sections if _is_new_file(ls)]
    if len(new) != 1:
        return None
    path, new_lines = new[0]
    folder, file_name = posixpath.split(path)
    kust = f"{folder}/{KUSTOMIZATION}"
    if (
        not path.startswith(MANIFESTS_PREFIX)
        or posixpath.normpath(path) != path
        or ".." in path.split("/")
        or not _NAME.fullmatch(file_name)
        or file_name in KUSTOMIZATION_NAMES
        or path in manifests
        or kust not in manifests
    ):
        return None
    text = _new_file_text(path, new_lines)
    kust_lines = [ls for p, ls in sections if p == kust]
    rest = [(p, ls) for p, ls in sections if p not in (path, kust)]
    if text is None or len(kust_lines) != 1 or any(_structural(ls) for _, ls in rest):
        return None
    if _structural(kust_lines[0]):
        return None
    if any(posixpath.basename(p) in KUSTOMIZATION_NAMES for p, _ in rest):
        return None
    try:
        kust_after = apply_patch(dict(manifests), "\n".join(kust_lines[0]) + "\n")[kust]
        if not _kustomization_ok(manifests[kust], kust_after, kust_lines[0], file_name):
            return None
        docs = [d for d in safe_load_all(text, path) if d is not None]
        if len(docs) != 1 or not isinstance(docs[0], dict):
            return None
        rest_patch = "".join("\n".join(ls) + "\n" for _, ls in rest)
        changed: frozenset[str] = frozenset()
        hits: set[str] = set()
        after_files = dict(manifests)
        if rest:
            facts = patch_facts(manifests, rest_patch)
            changed, hits = facts.changed, set(facts.hits)
            after_files = apply_patch(after_files, rest_patch)
        after_files[kust] = kust_after
        after_files[path] = text
        objects = parse_file(path, text, after_files)
        before_world = world_objects(manifests)
        world = world_objects(after_files)
    except (PatchRejected, ValueError):
        return None
    if len(objects) != 1:
        return None
    ((key, obj),) = objects.items()
    own_ns = (obj.get("metadata") or {}).get("namespace")
    if (
        key.kind != "NetworkPolicy"
        or obj.get("apiVersion") != API_VERSION
        or key.namespace != APP_NAMESPACE
        or (own_ns is not None and own_ns != APP_NAMESPACE)
        or _dir_namespace(path, after_files) not in (None, APP_NAMESPACE)
        or any(k.kind == key.kind and k.name == key.name for k in before_world)
        or key not in world
    ):
        return None
    selector = (obj.get("spec") or {}).get("podSelector")
    if not isinstance(selector, dict) or set(selector) != {"matchLabels"}:
        return None
    if not _label_map(selector["matchLabels"]):
        return None
    if not _selects_target(selector["matchLabels"], targets, world):
        return None
    labels, touched = object_facts(key, None, obj, world)
    if _denies_a_direction(obj["spec"]):
        labels.add("destructive")
    return Adoption(obj_ref(key), changed | frozenset(touched), frozenset(hits | labels))


def _denies_a_direction(spec: Mapping[str, Any]) -> bool:
    """A new policy that restricts a direction with no rule for it denies every connection
    that way (diffcheck only sees this when an existing policy's rules are emptied)."""
    declared = spec.get("policyTypes")
    types = {str(t) for t in declared} if isinstance(declared, list) and declared else None
    if types is None:
        types = {"Ingress", "Egress"} if spec.get("egress") else {"Ingress"}
    return any(d.capitalize() in types and not spec.get(d) for d in ("ingress", "egress"))
