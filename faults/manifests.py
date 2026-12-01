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

import yaml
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


class ManifestTree:
    """A directory of Kubernetes YAML (one or more documents per file)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        # path -> ((mtime_ns, size), [(kind, namespace, name), ...]); refreshed when a file changes
        self._index: dict[Path, tuple[tuple[int, int], list[tuple[Any, Any, Any]]]] = {}

    def _keys(self, path: Path) -> list[tuple[Any, Any, Any]]:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        cached = self._index.get(path)
        if cached is None or cached[0] != stamp:
            loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
            keys = []
            for doc in yaml.load_all(path.read_text(), Loader=loader):
                meta = (doc or {}).get("metadata") or {} if isinstance(doc, dict) else {}
                kind = doc.get("kind") if isinstance(doc, dict) else None
                ns = meta.get("namespace") or self._kustomize_namespace(path.parent)
                keys.append((kind, ns, meta.get("name")))
            self._index[path] = (stamp, keys)
        return self._index[path][1]

    def _kustomize_namespace(self, directory: Path) -> str | None:
        """The `namespace:` a kustomization.yaml sets for this directory (nearest one up to the
        root wins), i.e. the namespace a document without one ends up in."""
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        current = directory
        while True:
            kust = current / "kustomization.yaml"
            if kust.exists():
                ns = (yaml.load(kust.read_text(), Loader=loader) or {}).get("namespace")
                if ns:
                    return ns
            if current == self.root or self.root not in current.parents:
                return None
            current = current.parent

    def names(self, kind: str, namespace: str | None = None) -> list[str]:
        """Names of every `kind` object, in `namespace` only when one is given."""
        return sorted(
            n
            for p in self.files()
            for k, ns, n in self._keys(p)
            if k == kind and n and (namespace is None or ns in (None, namespace))
        )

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
            for i, (kind, ns, name) in enumerate(self._keys(path)):
                if kind == target.kind and name == target.name and ns in (None, target.namespace):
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
