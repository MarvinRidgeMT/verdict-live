"""What a proposal would change, rendered exactly the way `verify.apply_and_check` renders it.

The gate must judge the objects the cluster would receive, not the source files: kustomize
sets namespaces, can rewrite images and replicas, and `make sync` adds a ConfigMap hash to
readers. So the before/after views come from P3's `verify.gitops.render` / `build` (the same
calls `verify.apply.validate_patch` makes), and P3's own refusals are carried along.

Any failure to render is an `error`, which check 1 turns into `not_allowed`.
"""

from __future__ import annotations

import copy
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from verify import apply as p3_apply
from verify import gitops
from verify.sync_compat import CONFIG_HASH_ANNOTATION

ObjKey = tuple[str, str, str]  # (kind, namespace, name)
_DELETED_FILE = re.compile(r"^(deleted file mode|\+\+\+ /dev/null)", re.M)


@dataclass(frozen=True)
class ObjChange:
    key: ObjKey
    op: str  # modify | create | delete | resync
    before: dict[str, Any] | None
    after: dict[str, Any] | None

    @property
    def label(self) -> str:
        return "/".join(self.key)


@dataclass(frozen=True)
class Analysis:
    action: str  # patch | resync
    head: str | None
    changes: tuple[ObjChange, ...] = ()
    p3_refusals: tuple[str, ...] = ()
    error: str | None = None
    deletes_files: bool = False
    # reader Deployments whose only change is the config-hash `make sync` computes: not an
    # edit the agent made, so checks 1-2 skip them, but apply sends them and the dry run tries them
    derived: tuple[ObjChange, ...] = field(default_factory=tuple)
    # every rendered object after the change (blast radius: which pods a selector picks)
    objects: dict[ObjKey, dict[str, Any]] = field(default_factory=dict, compare=False, repr=False)


def _without_config_hash(obj: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(obj)
    tmpl_meta = ((out.get("spec") or {}).get("template") or {}).get("metadata") or {}
    annotations = tmpl_meta.get("annotations")
    if isinstance(annotations, dict):
        annotations.pop(CONFIG_HASH_ANNOTATION, None)
        if not annotations:
            tmpl_meta.pop("annotations")
    return out


def _is_derived(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """A reader Deployment whose only change is the hash `make sync` computes."""
    return before.get("kind") == "Deployment" and _without_config_hash(
        before
    ) == _without_config_hash(after)


def _render_after(repo: Path, patch_path: Path) -> dict[ObjKey, dict[str, Any]]:
    # Same temp tree apply uses (P3 verify/apply.py `_patched_tree`).
    with p3_apply._patched_tree(repo, patch_path) as tmp:
        return gitops.build(tmp / gitops.MANIFESTS_DIR)


def analyze_patch(diff: str, repo: Path) -> Analysis:
    deletes_files = bool(_DELETED_FILE.search(diff))
    try:
        head = gitops.head(repo)
        before = gitops.render(repo, "HEAD").objects
    except Exception as exc:  # noqa: BLE001 - cannot render HEAD: nothing can pass
        return Analysis("patch", None, error=f"cannot render Git HEAD: {type(exc).__name__}")
    with tempfile.TemporaryDirectory(prefix="verdict-gate-") as tmp:
        patch_path = Path(tmp) / "proposal.patch"
        patch_path.write_text(diff, encoding="utf-8")
        try:
            plan = p3_apply.validate_patch(repo, patch_path)
        except (subprocess.CalledProcessError, gitops.GitError, OSError, ValueError) as exc:
            return Analysis(
                "patch",
                head,
                error=f"the patch does not apply or render ({type(exc).__name__})",
                deletes_files=deletes_files,
            )
        try:
            after = _render_after(repo, patch_path)
        except (subprocess.CalledProcessError, gitops.GitError, OSError, ValueError) as exc:
            return Analysis(
                "patch",
                head,
                p3_refusals=plan.refusals,
                error=f"the patch does not apply or render ({type(exc).__name__})",
                deletes_files=deletes_files,
            )
    changes: list[ObjChange] = []
    derived: list[ObjChange] = []
    for key in sorted(before.keys() | after.keys()):
        b, a = before.get(key), after.get(key)
        if b == a:
            continue
        if b is None:
            changes.append(ObjChange(key, "create", None, a))
        elif a is None:
            changes.append(ObjChange(key, "delete", b, None))
        elif _is_derived(b, a):
            derived.append(ObjChange(key, "derived", b, a))
        else:
            changes.append(ObjChange(key, "modify", b, a))
    error = None if changes or plan.refusals else "the patch changes no rendered object"
    return Analysis(
        "patch",
        head,
        tuple(changes),
        tuple(plan.refusals),
        error,
        deletes_files,
        tuple(derived),
        after,
    )


def analyze_resync(target: dict[str, str], repo: Path) -> Analysis:
    key = (target["kind"], target["namespace"], target["name"])
    try:
        head = gitops.head(repo)
        objects = gitops.render(repo, "HEAD").objects
    except Exception as exc:  # noqa: BLE001
        return Analysis("resync", None, error=f"cannot render Git HEAD: {type(exc).__name__}")
    obj = objects.get(key)
    if obj is None:
        return Analysis("resync", head, error=f"{'/'.join(key)} is not in the rendered manifests")
    return Analysis("resync", head, (ObjChange(key, "resync", obj, obj),), objects=objects)


# --- adopt: one live-only object into Git -------------------------------------------------

LiveGet = Callable[[str, str, str], "dict[str, Any] | None"]
ADOPT_NAMESPACE = "boutique"
# Fields the API server adds or owns; never part of what a manifest says.
_SERVER_META = ("uid", "resourceVersion", "generation", "creationTimestamp", "managedFields",
                "selfLink", "deletionTimestamp", "deletionGracePeriodSeconds")  # fmt: skip
_LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
_FILE_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


def _file_sections(diff: str) -> list[tuple[str, list[str]]]:
    """(path, lines of that file's section) for each `diff --git` section."""
    sections: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        m = _FILE_HEADER.match(line)
        if m:
            if m.group(1) != m.group(2):
                sections.append(("<rename>", []))
                continue
            sections.append((m.group(2), []))
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            sections.append(("<preamble>", [line]))
    return sections


def adopt_shape_problem(diff: str, target: dict[str, str]) -> str | None:
    """None if the diff is exactly: one new file for `target` + one kustomization line."""
    kind, ns, name = target.get("kind"), target.get("namespace"), target.get("name")
    if ns != ADOPT_NAMESPACE:
        return f"adoption is only for namespace {ADOPT_NAMESPACE}"
    file_rel = f"{gitops.MANIFESTS_DIR}/{ns}/{str(kind).lower()}-{name}.yaml"
    kust_rel = f"{gitops.MANIFESTS_DIR}/{ns}/kustomization.yaml"
    sections = dict(_file_sections(diff))
    if len(_file_sections(diff)) != 2 or set(sections) != {file_rel, kust_rel}:
        return f"an adoption changes exactly {file_rel} (new) and {kust_rel}"
    new_lines = sections[file_rel]
    if not any(x.startswith("new file mode 100644") for x in new_lines) or not any(
        x == "--- /dev/null" for x in new_lines
    ):
        return f"{file_rel} must be a new regular file"
    if any(x.startswith(("-", "deleted", "old mode", "rename", "copy")) and x != "--- /dev/null"
           for x in new_lines):  # fmt: skip
        return f"{file_rel} must only be added"
    kust = sections[kust_rel]
    if any(
        x.startswith(("new file", "deleted", "old mode", "new mode", "rename", "copy"))
        for x in kust
    ):
        return f"{kust_rel} may only gain one line"
    added = [x[1:] for x in kust if x.startswith("+") and not x.startswith("+++ ")]
    removed = [x for x in kust if x.startswith("-") and not x.startswith("--- ")]
    entry = re.compile(rf"^\s*-\s+{re.escape(file_rel.rsplit('/', 1)[1])}\s*$")
    if removed or len(added) != 1 or not entry.fullmatch(added[0]):
        return f"{kust_rel} may only gain the one resources line for the new file"
    return None


# Fields an adoption must leave exactly as they are live (P3 PR #43): compared in full, so
# omitting one or writing a wider value (`podSelector: {}`) is a change, not a no-op.
EXACT_FIELDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "NetworkPolicy": (("spec", "podSelector"), ("spec", "policyTypes"), ("spec", "egress")),
    "Service": (("spec", "type"), ("spec", "selector")),
    "Deployment": (("spec", "selector"),),
}


def _get(obj: Any, path: tuple[str, ...]) -> tuple[bool, Any]:
    for key in path:
        if not isinstance(obj, dict) or key not in obj:
            return False, None
        obj = obj[key]
    return True, obj


def _with_exact_fields(kind: str, before: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(before)
    for path in EXACT_FIELDS.get(kind, ()):
        present, value = _get(live, path)
        parent = out
        for key in path[:-1]:
            parent = parent.setdefault(key, {})
        if present:
            parent[path[-1]] = copy.deepcopy(value)
        else:
            parent.pop(path[-1], None)
    return out


def _appends_only(before_text: str, after_text: str, file_name: str) -> bool:
    """The kustomization's only change is `file_name` appended to `resources`."""
    import yaml

    try:
        before, after = yaml.safe_load(before_text), yaml.safe_load(after_text)
    except yaml.YAMLError:
        return False
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    resources = before.get("resources") or []
    return after == {**before, "resources": [*resources, file_name]}


def _clean_live(obj: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(obj)
    out.pop("status", None)
    meta = out.get("metadata") or {}
    for key in _SERVER_META:
        meta.pop(key, None)
    annotations = meta.get("annotations")
    if isinstance(annotations, dict):
        annotations.pop(_LAST_APPLIED, None)
        if not annotations:
            meta.pop("annotations")
    return out


def project(live: Any, shape: Any) -> Any:
    """`live` reduced to the fields `shape` (the adopted manifest) sets. A server-side apply
    under its own field manager leaves the other fields as they are, so only these can
    change. Lists of equal length are projected item by item (server defaults inside items,
    like a port's protocol, don't count as changes)."""
    if isinstance(live, dict) and isinstance(shape, dict):
        return {k: project(live[k], shape[k]) for k in shape if k in live}
    if isinstance(live, list) and isinstance(shape, list) and len(live) == len(shape):
        return [project(a, b) for a, b in zip(live, shape, strict=True)]
    return copy.deepcopy(live)


def analyze_adopt(diff: str, target: dict[str, str], repo: Path, live_get: LiveGet) -> Analysis:
    key = (target["kind"], target["namespace"], target["name"])
    problem = adopt_shape_problem(diff, target)
    if problem:
        return Analysis("adopt", None, error=problem)
    try:
        head = gitops.head(repo)
        before = gitops.render(repo, "HEAD").objects
    except Exception as exc:  # noqa: BLE001
        return Analysis("adopt", None, error=f"cannot render Git HEAD: {type(exc).__name__}")
    if key in before:
        return Analysis("adopt", head, error=f"{'/'.join(key)} is already in Git; propose a patch")
    kust_rel = f"{gitops.MANIFESTS_DIR}/{key[1]}/kustomization.yaml"
    file_name = f"{key[0].lower()}-{key[2]}.yaml"
    with tempfile.TemporaryDirectory(prefix="verdict-gate-") as tmp:
        patch_path = Path(tmp) / "adopt.patch"
        patch_path.write_text(diff, encoding="utf-8")
        try:
            with p3_apply._patched_tree(repo, patch_path) as tree:
                after = gitops.build(tree / gitops.MANIFESTS_DIR)
                kust_after = (tree / kust_rel).read_text(encoding="utf-8")
            kust_before = gitops.git(repo, "show", f"HEAD:{kust_rel}")
        except (subprocess.CalledProcessError, gitops.GitError, OSError, ValueError) as exc:
            return Analysis(
                "adopt", head, error=f"the adoption does not apply or render ({type(exc).__name__})"
            )
    if not _appends_only(kust_before, kust_after, file_name):
        return Analysis("adopt", head, error=f"{kust_rel} may only append {file_name} to resources")
    added = sorted(after.keys() - before.keys())
    changed = [
        k
        for k in before.keys() & after.keys()
        if before[k] != after[k] and not _is_derived(before[k], after[k])
    ]
    if added != [key] or changed or before.keys() - after.keys():
        return Analysis(
            "adopt", head, error=f"an adoption may only add {'/'.join(key)}, nothing else"
        )
    live = live_get(*key)  # a failure raises: the rule checks block on it
    if live is None:
        return Analysis(
            "adopt", head, error=f"{'/'.join(key)} does not exist live; nothing to adopt"
        )
    manifest, clean = after[key], _clean_live(live)
    before_view = _with_exact_fields(key[0], project(clean, manifest), clean)
    return Analysis("adopt", head, (ObjChange(key, "adopt", before_view, manifest),), objects=after)
