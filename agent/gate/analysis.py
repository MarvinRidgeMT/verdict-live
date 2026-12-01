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
    return Analysis("resync", head, (ObjChange(key, "resync", obj, obj),))
