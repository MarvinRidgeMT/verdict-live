"""Minimal RFC 6902 JSON-patch (add / replace / remove) and Kubernetes quantity helpers.

One representation for both injection methods: a family turns an object into a list of ops.
`commit` applies the ops to the YAML document in Git; `drift` sends the same ops to
`kubectl patch --type=json`. The ops work on plain dicts/lists and on ruamel round-trip types.
"""

from __future__ import annotations

import copy
import re
from typing import Any

Op = dict[str, Any]


class PatchError(ValueError):
    pass


def escape(segment: str) -> str:
    return segment.replace("~", "~0").replace("/", "~1")


def _unescape(segment: str) -> str:
    return segment.replace("~1", "/").replace("~0", "~")


def pointer(*segments: str | int) -> str:
    return "".join("/" + escape(str(s)) for s in segments)


def _split(path: str) -> list[str]:
    if not path.startswith("/"):
        raise PatchError(f"bad JSON pointer {path!r}")
    return [_unescape(p) for p in path.split("/")[1:]]


def _walk(doc: Any, parts: list[str]) -> Any:
    node = doc
    for part in parts:
        if isinstance(node, list):
            node = node[int(part)]
        elif isinstance(node, dict):
            if part not in node:
                raise PatchError(f"path segment {part!r} not found")
            node = node[part]
        else:
            raise PatchError(f"cannot descend into {type(node).__name__} at {part!r}")
    return node


def get(doc: Any, path: str, default: Any = None) -> Any:
    try:
        return _walk(doc, _split(path))
    except (PatchError, IndexError, ValueError, KeyError):
        return default


def apply_ops(doc: Any, ops: list[Op]) -> Any:
    """Apply ops to `doc` in place and return it. Callers pass a copy if they need the original."""
    for op in ops:
        parts = _split(op["path"])
        parent = _walk(doc, parts[:-1])
        key = parts[-1]
        kind = op["op"]
        if isinstance(parent, list):
            idx = len(parent) if key == "-" else int(key)
            if kind == "add":
                parent.insert(idx, op["value"])
            elif kind == "replace":
                parent[idx] = op["value"]
            elif kind == "remove":
                del parent[idx]
            else:
                raise PatchError(f"unsupported op {kind}")
        elif isinstance(parent, dict):
            if kind in ("add", "replace"):
                if kind == "replace" and key not in parent:
                    raise PatchError(f"replace of missing key {op['path']}")
                parent[key] = op["value"]
            elif kind == "remove":
                if key not in parent:
                    raise PatchError(f"remove of missing key {op['path']}")
                del parent[key]
            else:
                raise PatchError(f"unsupported op {kind}")
        else:
            raise PatchError(f"parent of {op['path']} is not a container")
    return doc


def applied(doc: Any, ops: list[Op]) -> Any:
    return apply_ops(copy.deepcopy(doc), ops)


def set_path(doc: Any, path: str, value: Any) -> list[Op]:
    """Ops that set `path` to `value`, creating missing parent maps on the way."""
    parts = _split(path)
    ops: list[Op] = []
    node = doc
    for i, part in enumerate(parts[:-1]):
        if isinstance(node, list):
            node = node[int(part)]          # list indexes must already exist
            continue
        nxt = node.get(part) if isinstance(node, dict) else None
        if nxt is None:
            # Build the rest of the tree in a single add.
            tail: Any = value
            for seg in reversed(parts[i + 1:]):
                tail = {seg: tail}
            return ops + [{"op": "add", "path": pointer(*parts[: i + 1]), "value": tail}]
        node = nxt
    exists = isinstance(node, dict) and parts[-1] in node
    ops.append({"op": "replace" if exists else "add", "path": path, "value": value})
    return ops


# ---------------------------------------------------------------------------- quantities

_BIN = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}
_DEC = {"k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "m": 10**-3, "": 1}
_QTY = re.compile(r"^([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)$")


def parse_quantity(value: str | int | float) -> float:
    """Parse a Kubernetes quantity (memory in bytes, cpu in cores)."""
    m = _QTY.match(str(value).strip())
    if not m:
        raise ValueError(f"not a quantity: {value!r}")
    number, suffix = float(m.group(1)), m.group(2)
    if suffix in _BIN:
        return number * _BIN[suffix]
    if suffix in _DEC:
        return number * _DEC[suffix]
    raise ValueError(f"unknown quantity suffix in {value!r}")
