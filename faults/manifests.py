"""Find and edit objects in platform/manifests/ without reformatting the files.

Commits made by the injector must look like a person's edit: a one- or two-line diff, comments
and key order kept. ruamel.yaml's round-trip mode keeps both, and we match each file's own
list indentation.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from faults.model import Target
from faults.ops import Op, apply_ops

_SEQ_BLOCK = re.compile(r"^(?P<key> *)[A-Za-z_][\w.-]*:\s*\n(?P<dash> *)- ", re.MULTILINE)


def _yaml_for(text: str) -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    m = _SEQ_BLOCK.search(text)
    if m and len(m.group("dash")) == len(m.group("key")):
        y.indent(mapping=2, sequence=2, offset=0)  # "key:\n- item"
    else:
        y.indent(mapping=2, sequence=4, offset=2)  # "key:\n  - item"
    return y


def _plain(node: Any) -> Any:
    return json.loads(json.dumps(node, default=str))


def _matches(doc: Any, target: Target) -> bool:
    if not isinstance(doc, dict):
        return False
    meta = doc.get("metadata") or {}
    ns = meta.get("namespace")
    return (
        doc.get("kind") == target.kind
        and meta.get("name") == target.name
        and (ns is None or ns == target.namespace)
    )


class ManifestTree:
    """A directory of Kubernetes YAML (one or more documents per file)."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def files(self) -> list[Path]:
        return sorted(
            p
            for p in self.root.rglob("*.yaml")
            if p.name not in ("kustomization.yaml", "kustomization.yml")
        )

    def _load(self, path: Path) -> tuple[YAML, list[Any], str]:
        text = path.read_text()
        y = _yaml_for(text)
        return y, list(y.load_all(text)), text

    def find(self, target: Target) -> tuple[Path, int] | None:
        for path in self.files():
            _, docs, _ = self._load(path)
            for i, doc in enumerate(docs):
                if _matches(doc, target):
                    return path, i
        return None

    def get(self, target: Target) -> dict[str, Any] | None:
        hit = self.find(target)
        if hit is None:
            return None
        _, docs, _ = self._load(hit[0])
        return _plain(docs[hit[1]])

    def apply_ops(self, target: Target, ops: list[Op]) -> Path:
        hit = self.find(target)
        if hit is None:
            raise FileNotFoundError(f"{target.ref} is not in {self.root}")
        path, idx = hit
        y, docs, text = self._load(path)
        apply_ops(docs[idx], ops)
        buf = io.StringIO()
        if text.lstrip().startswith("---"):
            y.explicit_start = True
        y.dump_all(docs, buf)
        path.write_text(buf.getvalue())
        return path

    def add_object(self, doc: dict[str, Any], near: Target | None = None) -> Path:
        """Write a new object to its own file next to `near` (or at the root) and list it in
        that directory's kustomization.yaml."""
        directory = self.root
        if near is not None and (hit := self.find(near)) is not None:
            directory = hit[0].parent
        name = f"{doc['metadata']['name']}-{doc['kind'].lower()}.yaml"
        path = directory / name
        y = YAML()
        y.indent(mapping=2, sequence=4, offset=2)
        buf = io.StringIO()
        y.dump(doc, buf)
        path.write_text(buf.getvalue())
        self._add_to_kustomization(directory, name)
        return path

    def remove_object_file(self, path: Path) -> None:
        kust = path.parent / "kustomization.yaml"
        if kust.exists():
            y = YAML()
            data = y.load(kust.read_text())
            resources = data.get("resources") or []
            if path.name in resources:
                resources.remove(path.name)
                buf = io.StringIO()
                y.dump(data, buf)
                kust.write_text(buf.getvalue())
        path.unlink()

    def _add_to_kustomization(self, directory: Path, filename: str) -> None:
        kust = directory / "kustomization.yaml"
        if not kust.exists():
            return
        text = kust.read_text()
        y = _yaml_for(text)
        data = y.load(text)
        resources = data.setdefault("resources", [])
        if filename not in resources:
            resources.append(filename)
        buf = io.StringIO()
        y.dump(data, buf)
        kust.write_text(buf.getvalue())

    def add_comment(self, target: Target, comment: str) -> Path:
        """Harmless decoy edit: add a comment line above the object's file content."""
        hit = self.find(target)
        if hit is None:
            raise FileNotFoundError(f"{target.ref} is not in {self.root}")
        path = hit[0]
        lines = path.read_text().splitlines(keepends=True)
        i = 0
        while i < len(lines) and lines[i].startswith("#"):
            i += 1
        lines.insert(i, f"# {comment}\n")
        path.write_text("".join(lines))
        return path
