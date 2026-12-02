"""Helpers for comparing Kubernetes objects: flatten to paths, diff, parse quantities."""

from __future__ import annotations

import re
from typing import Any

# Only these top-level sections describe desired state; metadata/status are noise.
COMPARED_SECTIONS = ("spec", "data")
# Paths ignored when diffing (restart bumps, sync stamps).
IGNORED_PREFIXES = ("spec.template.metadata.annotations",)

_QUANTITY = re.compile(r"^([0-9.]+)([a-zA-Z]*)$")
_SUFFIX = {
    "": 1.0,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "Ki": 1024.0,
    "Mi": 1024.0**2,
    "Gi": 1024.0**3,
    "Ti": 1024.0**4,
}


def parse_quantity(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    m = _QUANTITY.match(str(value).strip())
    if not m or m.group(2) not in _SUFFIX:
        raise ValueError(f"not a Kubernetes quantity: {value!r}")
    return float(m.group(1)) * _SUFFIX[m.group(2)]


def _flatten(node: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(node, dict):
        for k in sorted(node):
            _flatten(node[k], f"{prefix}.{k}" if prefix else k, out)
    elif isinstance(node, list) and node and all(isinstance(x, dict) and "name" in x for x in node):
        for item in node:
            _flatten(item, f"{prefix}[{item['name']}]", out)
    elif isinstance(node, list):
        out[prefix] = list(node)
    else:
        out[prefix] = node


def flatten(obj: dict[str, Any] | None) -> dict[str, Any]:
    """Flatten the desired-state sections of an object. Lists of named dicts are keyed by name."""
    out: dict[str, Any] = {}
    if not obj:
        return out
    for section in COMPARED_SECTIONS:
        if section in obj:
            _flatten(obj[section], section, out)
    return {k: v for k, v in out.items() if not k.startswith(IGNORED_PREFIXES)}


def diff_paths(a: dict[str, Any] | None, b: dict[str, Any] | None) -> set[str]:
    fa, fb = flatten(a), flatten(b)
    return {k for k in fa.keys() | fb.keys() if fa.get(k, _MISSING) != fb.get(k, _MISSING)}


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()


def get_path(obj: dict[str, Any] | None, path: str) -> Any:
    return flatten(obj).get(path, _MISSING)


def is_missing(value: Any) -> bool:
    return value is _MISSING


def template_annotations(obj: dict[str, Any] | None) -> dict[str, Any]:
    if not obj:
        return {}
    return obj.get("spec", {}).get("template", {}).get("metadata", {}).get("annotations", {}) or {}


def container_path(container: str | None, *rest: str) -> str:
    c = f"[{container}]" if container else ""
    return "spec.template.spec.containers" + c + "." + ".".join(rest)


def set_path(obj: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """Return a deep copy of obj with a flattened path set (or removed when value is _MISSING)."""
    import copy

    out = copy.deepcopy(obj)
    tokens = re.findall(r"[^.\[\]]+|\[[^\]]+\]", path)
    node: Any = out
    for i, tok in enumerate(tokens):
        last = i == len(tokens) - 1
        if tok.startswith("["):
            name = tok[1:-1]
            match = next((x for x in node if isinstance(x, dict) and x.get("name") == name), None)
            if match is None:
                if last and is_missing(value):
                    return out
                match = {"name": name}
                node.append(match)
            if last:
                if is_missing(value):
                    node.remove(match)
                else:
                    match.clear()
                    match.update(value)
                return out
            node = match
        else:
            if last:
                if is_missing(value):
                    node.pop(tok, None)
                else:
                    node[tok] = value
                return out
            nxt = tokens[i + 1]
            node = node.setdefault(tok, [] if nxt.startswith("[") else {})
    return out


MISSING = _MISSING
