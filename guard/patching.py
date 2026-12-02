"""Apply a kubectl patch to an object, so the guard can compare before and after.

- JSON merge patch (RFC 7386): maps merge recursively, `null` deletes a key, lists replace.
- Strategic merge patch (kubectl's default): like merge, but lists of named items merge by their
  merge key (containers by name, env by name, ports by containerPort, ...), and
  `"$patch": "delete"` on an item removes it. Other directives are refused.
- JSON patch (RFC 6902): add, remove, replace, move, copy, test.

Anything malformed or unsupported raises ValueError; the caller treats it as unverifiable.
"""

from __future__ import annotations

import copy
from typing import Any

# kubectl's strategic-merge keys for the lists the guard cares about (core/v1 PodSpec,
# Container). Source: Kubernetes API reference, x-kubernetes-patch-merge-key annotations.
MERGE_KEYS = {
    "containers": "name",
    "initContainers": "name",
    "ephemeralContainers": "name",
    "env": "name",
    "volumes": "name",
    "volumeMounts": "mountPath",
    "ports": "containerPort",
    "imagePullSecrets": "name",
}
_DIRECTIVES = frozenset({"$patch", "$retainKeys", "$setElementOrder", "$deleteFromPrimitiveList"})


def _merge_key(field: str, items: list[Any]) -> str:
    """The merge key for a named list. `ports` merges on containerPort in a container and on
    port in a Service: pick the one the items carry."""
    if field == "ports" and any(
        isinstance(i, dict) and "port" in i and "containerPort" not in i for i in items
    ):
        return "port"
    return MERGE_KEYS[field]


def _merge_list(base: list[Any], patch: list[Any], key: str) -> list[Any]:
    out = [copy.deepcopy(item) for item in base]
    for item in patch:
        if not isinstance(item, dict) or key not in item:
            raise ValueError(f"strategic list item without merge key {key!r}")
        index = next(
            (i for i, cur in enumerate(out) if isinstance(cur, dict) and cur.get(key) == item[key]),
            None,
        )
        if item.get("$patch") == "delete":
            if index is not None:
                out.pop(index)
            continue
        if index is None:
            out.append(apply_merge_patch({}, item, strategic=True))
        else:
            out[index] = apply_merge_patch(out[index], item, strategic=True)
    return out


def apply_merge_patch(obj: Any, patch: Any, *, strategic: bool) -> Any:
    """A new object: `patch` merged into `obj` (RFC 7386, or strategic when asked).

    Strategic directives inside a map: `$patch: delete` removes the map, `$patch: replace`
    replaces it with the rest of the patch map. A `$patch` on the object itself, any other
    directive, or a non-string key raises ValueError (unverifiable)."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    out = copy.deepcopy(obj) if isinstance(obj, dict) else {}
    for key, value in patch.items():
        if not isinstance(key, str):
            raise ValueError(f"non-string key {key!r}")  # JSON objects only have string keys
        if key.startswith("$"):
            # $patch on the object itself, $retainKeys, $setElementOrder/x,
            # $deleteFromPrimitiveList/x: a list item's or a map's $patch is handled by its parent
            raise ValueError(f"unsupported patch directive {key}")
        if value is None:
            out.pop(key, None)
        elif strategic and isinstance(value, dict) and value.get("$patch") == "delete":
            out.pop(key, None)  # the whole map goes
        elif strategic and isinstance(value, dict) and value.get("$patch") == "replace":
            rest = {k: v for k, v in value.items() if k != "$patch"}
            out[key] = apply_merge_patch({}, rest, strategic=True)
        elif strategic and key in MERGE_KEYS and isinstance(value, list):
            out[key] = _merge_list(out.get(key) or [], value, _merge_key(key, value))
        elif isinstance(value, dict):
            out[key] = apply_merge_patch(out.get(key), value, strategic=strategic)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _pointer(path: str) -> list[str]:
    if path == "":
        return []
    if not path.startswith("/"):
        raise ValueError(f"bad JSON pointer {path!r}")
    return [p.replace("~1", "/").replace("~0", "~") for p in path[1:].split("/")]


def _parent(doc: Any, parts: list[str]) -> tuple[Any, str]:
    if not parts:
        raise ValueError("operation on the whole document")
    node = doc
    for part in parts[:-1]:
        if isinstance(node, dict):
            node = node[part]
        elif isinstance(node, list):
            node = node[int(part)]
        else:
            raise ValueError(f"path goes through a scalar at {part!r}")
    return node, parts[-1]


def _get(doc: Any, parts: list[str]) -> Any:
    node = doc
    for part in parts:
        node = node[part] if isinstance(node, dict) else node[int(part)]
    return node


def _add(doc: Any, parts: list[str], value: Any) -> None:
    parent, last = _parent(doc, parts)
    if isinstance(parent, list):
        if last == "-":
            parent.append(value)
        else:
            parent.insert(int(last), value)
    elif isinstance(parent, dict):
        parent[last] = value
    else:
        raise ValueError("add into a scalar")


def _remove(doc: Any, parts: list[str]) -> Any:
    parent, last = _parent(doc, parts)
    if isinstance(parent, list):
        return parent.pop(int(last))
    return parent.pop(last)


def apply_json_patch(obj: Any, ops: list[Any]) -> Any:
    """A new object with the RFC 6902 operations applied. ValueError on any failure."""
    doc = copy.deepcopy(obj)
    try:
        for op in ops:
            kind, parts = op["op"], _pointer(op["path"])
            if kind == "add":
                _add(doc, parts, copy.deepcopy(op["value"]))
            elif kind == "remove":
                _remove(doc, parts)
            elif kind == "replace":
                _remove(doc, parts)
                _add(doc, parts, copy.deepcopy(op["value"]))
            elif kind == "move":
                value = _remove(doc, _pointer(op["from"]))
                _add(doc, parts, value)
            elif kind == "copy":
                _add(doc, parts, copy.deepcopy(_get(doc, _pointer(op["from"]))))
            elif kind == "test":
                if _get(doc, parts) != op["value"]:
                    raise ValueError("JSON patch test failed")
            else:
                raise ValueError(f"unknown JSON patch op {kind!r}")
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"JSON patch does not apply: {type(exc).__name__}") from exc
    return doc
