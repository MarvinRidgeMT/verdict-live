"""Materialize `platform/manifests/` at a Git rev, apply a patch in isolation, parse objects.

The patch is applied with `git apply` inside an empty temporary directory that holds only
the files the patch touches, never in a checkout, so a bad patch can't change anything on
disk that matters. YAML is parsed with a safe loader that also refuses aliases.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from verify.shadow.patchfile import MANIFESTS_PREFIX, YAML_SUFFIXES, PatchRejected, parse_patch

DEFAULT_NAMESPACE = "boutique"
GIT_TIMEOUT_S = 30
_REGULAR_FILE_MODES = ("100644", "100755")
_KUSTOMIZE_API = "kustomize.config.k8s.io/"

CLUSTER_SCOPED_KINDS = frozenset(
    {
        "APIService",
        "CSIDriver",
        "ClusterRole",
        "ClusterRoleBinding",
        "CustomResourceDefinition",
        "IngressClass",
        "MutatingWebhookConfiguration",
        "Namespace",
        "Node",
        "PersistentVolume",
        "PriorityClass",
        "RuntimeClass",
        "StorageClass",
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
        "ValidatingWebhookConfiguration",
        "VolumeAttachment",
    }
)


@dataclass(frozen=True, order=True)
class ObjKey:
    kind: str
    namespace: str  # "" for cluster-scoped kinds
    name: str

    def __str__(self) -> str:
        where = f"{self.namespace}/" if self.namespace else ""
        return f"{self.kind} {where}{self.name}"


def _git(repo: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )


def read_tree(repo: Path, rev: str = "HEAD") -> dict[str, str]:
    """Return {path: text} for every regular YAML file under platform/manifests/ at `rev`."""
    if rev.startswith("-"):
        raise PatchRejected(f"invalid rev {rev!r}")
    resolved = _git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if resolved.returncode != 0:
        raise PatchRejected(f"unknown rev {rev!r} in {repo}")
    commit = resolved.stdout.strip()
    listing = _git(repo, "ls-tree", "-r", "-z", commit, "--", MANIFESTS_PREFIX)
    if listing.returncode != 0:
        raise PatchRejected(f"could not list {MANIFESTS_PREFIX} at {rev}: {listing.stderr}")

    files: dict[str, str] = {}
    for entry in filter(None, listing.stdout.split("\x00")):
        meta, path = entry.split("\t", 1)
        mode, obj_type, blob = meta.split()
        if obj_type != "blob" or mode not in _REGULAR_FILE_MODES:
            continue  # symlinks and submodules are never read
        if not path.endswith(YAML_SUFFIXES):
            continue
        content = _git(repo, "cat-file", "blob", blob)
        if content.returncode != 0:
            raise PatchRejected(f"could not read {path} at {rev}")
        files[path] = content.stdout
    return files


def apply_patch(files: dict[str, str], patch: str) -> dict[str, str]:
    """Return a new {path: text} with `patch` applied; `files` is left unchanged."""
    touched = parse_patch(patch).paths
    missing = [p for p in touched if p not in files]
    if missing:
        raise PatchRejected(f"the patch edits {missing[0]!r}, which is not in the manifests")

    with tempfile.TemporaryDirectory(prefix="verdict-fixtest-") as tmp:
        root = Path(tmp).resolve()
        for rel in touched:
            target = (root / rel).resolve()
            if not target.is_relative_to(root):
                raise PatchRejected(f"path {rel!r} escapes the manifests directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(files[rel], encoding="utf-8")
        env = {
            **os.environ,
            "GIT_CEILING_DIRECTORIES": str(root.parent),  # never discover a parent repo
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        result = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=root,
            input=patch,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            env=env,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip().splitlines()[:1]
            raise PatchRejected(f"the patch does not apply to Git HEAD ({' '.join(detail)})"[:300])
        patched = {rel: (root / rel).read_text(encoding="utf-8") for rel in touched}
    return {**files, **patched}


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses YAML aliases (no billion-laughs, no shared mutable nodes)."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(
                None, None, "YAML aliases are not allowed", event.start_mark
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError:
                continue  # unhashable key: SafeLoader itself rejects it below
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def safe_load_all(text: str, path: str) -> list[Any]:
    try:
        return list(yaml.load_all(text, Loader=_NoAliasLoader))  # noqa: S506 (safe subclass)
    except yaml.YAMLError as exc:
        message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        if "alias" in str(exc):
            raise PatchRejected(f"{path} uses a YAML alias, which is not allowed") from exc
        raise PatchRejected(f"invalid YAML in {path}: {message}"[:300]) from exc


def _key_for(doc: dict[str, Any], path: str) -> ObjKey:
    kind = doc.get("kind")
    meta = doc.get("metadata") or {}
    name = meta.get("name") if isinstance(meta, dict) else None
    if not isinstance(kind, str) or not isinstance(name, str) or not name:
        raise PatchRejected(f"a document in {path} has no kind or metadata.name")
    if kind in CLUSTER_SCOPED_KINDS:
        return ObjKey(kind, "", name)
    namespace = meta.get("namespace") or DEFAULT_NAMESPACE
    return ObjKey(kind, str(namespace), name)


def parse_objects(files: dict[str, str]) -> dict[ObjKey, dict[str, Any]]:
    """Parse every Kubernetes object in `files`, keyed by (kind, namespace, name)."""
    objects: dict[ObjKey, dict[str, Any]] = {}
    for path in sorted(files):
        for doc in safe_load_all(files[path], path):
            if doc is None:
                continue
            if not isinstance(doc, dict):
                raise PatchRejected(f"a document in {path} is not a mapping")
            if str(doc.get("apiVersion", "")).startswith(_KUSTOMIZE_API):
                continue
            key = _key_for(doc, path)
            if key in objects:
                raise PatchRejected(f"{key} is defined twice")
            objects[key] = doc
    return objects
