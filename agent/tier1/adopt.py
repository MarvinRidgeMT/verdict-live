"""Adopt an object that exists only in the cluster into Git, corrected (drift faults).

The model returns just the corrected object. Code builds the patch: one new manifest file in
the target's namespace dir plus one added line in that dir's kustomization.yaml, and checks it:
the new file is exactly the target object, it changes only allowlisted fields relative to the
live object (patch_scope, the same rules as a normal fix), adds no secret references, and the
patch applies cleanly. The next sync applies it over the live object (a patch, not a create).
"""

from __future__ import annotations

import difflib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from agent.tier1 import patch_scope

MANIFESTS = PurePosixPath("platform/manifests")
KEEP_METADATA = ("name", "namespace", "labels")
DROP_TOP = ("status",)
GIT_APPLY_TIMEOUT_S = 15


def clean_live(obj: dict[str, Any]) -> dict[str, Any]:
    """The live object as a manifest: no status, uid, resourceVersion, managedFields or
    annotations (last-applied etc.)."""
    meta = obj.get("metadata") or {}
    out: dict[str, Any] = {k: v for k, v in obj.items() if k not in (*DROP_TOP, "metadata")}
    out["metadata"] = {k: meta[k] for k in KEEP_METADATA if k in meta}
    return out


def new_path(target: str) -> str:
    kind, namespace, name = target.split("/")
    return str(MANIFESTS / namespace / f"{kind.lower()}-{name}.yaml")


def _kustomization(target: str) -> str:
    return str(MANIFESTS / target.split("/")[1] / "kustomization.yaml")


def _with_resource(text: str, filename: str) -> str:
    """kustomization.yaml text with `filename` appended to `resources:` (same indent)."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if re.match(r"^resources:\s*$", ln)), None)
    if start is None:
        raise ValueError("kustomization.yaml has no block-style resources: list")
    end, indent = start + 1, "  "
    while end < len(lines) and re.match(r"^\s+-\s", lines[end]):
        indent = re.match(r"^(\s+)-", lines[end]).group(1)
        end += 1
    return "".join(lines[:end] + [f"{indent}- {filename}\n"] + lines[end:])


def build_patch(target: str, manifest_text: str, repo_root: Path) -> str:
    rel_new, rel_k = new_path(target), _kustomization(target)
    old_k = (repo_root / rel_k).read_text(encoding="utf-8")
    new_k = _with_resource(old_k, PurePosixPath(rel_new).name)
    body = manifest_text if manifest_text.endswith("\n") else manifest_text + "\n"
    add = difflib.unified_diff([], body.splitlines(keepends=True), "/dev/null", f"b/{rel_new}")
    kust = difflib.unified_diff(
        old_k.splitlines(keepends=True), new_k.splitlines(keepends=True), f"a/{rel_k}", f"b/{rel_k}"
    )
    return "".join(add) + "".join(kust)


def _single_doc(manifest_text: str) -> dict[str, Any] | str:
    try:
        docs = [d for d in yaml.safe_load_all(manifest_text) if d is not None]
    except yaml.YAMLError as exc:
        return f"manifest is not valid YAML: {str(exc)[:120]}"
    if len(docs) != 1 or not isinstance(docs[0], dict):
        return "manifest must hold exactly one object"
    return docs[0]


def _identity_problems(doc: dict[str, Any], target: str, live: dict[str, Any]) -> list[str]:
    kind, namespace, name = target.split("/")
    meta = doc.get("metadata") or {}
    got = (doc.get("kind"), meta.get("namespace", namespace), meta.get("name"))
    if got != (kind, namespace, name):
        return [f"manifest must be the target {target}, got {'/'.join(map(str, got))}"]
    if doc.get("apiVersion") != live.get("apiVersion"):
        return [f"apiVersion must stay {live.get('apiVersion')}"]
    return []


def _applies(patch: str, repo_root: Path, rel_k: str) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="tier1-adopt-") as tmp:
        dest = Path(tmp) / rel_k
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(repo_root / rel_k, dest)
        try:
            done = subprocess.run(
                ["git", "apply", "--check", "-"],
                input=patch,
                text=True,
                cwd=tmp,
                capture_output=True,
                timeout=GIT_APPLY_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [f"patch does not apply: {type(exc).__name__}"]
    return [] if done.returncode == 0 else [f"patch does not apply: {done.stderr.strip()[:200]}"]


def check(
    manifest_text: str, target: str, live: dict[str, Any], cause_label: str, repo_root: Path
) -> tuple[list[str], str]:
    """(problems, patch). An empty problem list means the adoption patch is acceptable."""
    doc = _single_doc(manifest_text)
    if isinstance(doc, str):
        return [doc], ""
    problems = _identity_problems(doc, target, live)
    if problems:
        return problems, ""
    before = clean_live(live)
    after = {**doc, "metadata": {**before["metadata"], **(doc.get("metadata") or {})}}
    problems = patch_scope.check_target(before, after, target.split("/")[0], cause_label)
    if problems:
        return problems, ""
    if (repo_root / new_path(target)).exists():
        return [f"{new_path(target)} already exists"], ""
    try:
        patch = build_patch(target, manifest_text, repo_root)
    except (OSError, ValueError) as exc:
        return [f"cannot build the adoption patch: {exc}"], ""
    return _applies(patch, repo_root, _kustomization(target)), patch


def live_yaml(live: dict[str, Any]) -> str:
    return yaml.safe_dump(clean_live(live), sort_keys=False)
