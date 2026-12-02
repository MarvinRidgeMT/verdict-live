"""Strategic-merge delta between two versions of one object (Kubernetes semantics for the
fields fixes touch), and a local apply for tests and expected-state checks.

Why a delta and not a full apply: a fix must change only what its commit changed. If the
live object also carries a drift fault, a full apply from Git would silently remove it,
and a wrong fix would pass verify. Undo applies the inverse delta for the same reason.

Merge keys follow the Kubernetes API: containers, initContainers, env, volumes and
imagePullSecrets by `name`; volumeMounts by `mountPath`; container ports by `containerPort`; Service
ports by `port`. Every other list is replaced whole, as the API server does.
"""

from __future__ import annotations

import copy
from typing import Any

_NAME_KEYED = frozenset({"containers", "initContainers", "env", "volumes", "imagePullSecrets"})
DELETE = "$patch"


def _merge_key(field: str, items: list[Any]) -> str | None:
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    if field in _NAME_KEYED:
        return "name"
    if field == "volumeMounts":
        return "mountPath"
    if field == "ports":
        if all("containerPort" in i for i in items):
            return "containerPort"
        if all("port" in i for i in items):
            return "port"
    return None


def delta(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """The strategic merge patch that turns `old` into `new` ({} if they are equal)."""
    patch: dict[str, Any] = {}
    for key in old.keys() - new.keys():
        patch[key] = None
    for key, value in new.items():
        if key not in old:
            patch[key] = copy.deepcopy(value)
            continue
        before = old[key]
        if isinstance(before, dict) and isinstance(value, dict):
            sub = delta(before, value)
            if sub:
                patch[key] = sub
        elif isinstance(before, list) and isinstance(value, list):
            sub_list = _list_delta(key, before, value)
            if sub_list is not None:
                patch[key] = sub_list
        elif before != value:
            patch[key] = copy.deepcopy(value)
    return patch


def _list_delta(field: str, old: list[Any], new: list[Any]) -> list[Any] | None:
    if old == new:
        return None
    mk = _merge_key(field, old + new)
    if mk is None:
        return copy.deepcopy(new)
    old_by = {i[mk]: i for i in old}
    new_keys = {i[mk] for i in new}
    out: list[Any] = []
    for item in new:
        before = old_by.get(item[mk])
        if before is None:
            out.append(copy.deepcopy(item))
        else:
            sub = delta(before, item)
            if sub:
                out.append({mk: item[mk], **sub})
    out += [{mk: k, DELETE: "delete"} for k in old_by if k not in new_keys]
    return out or None


def apply_delta(obj: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Apply a strategic merge patch locally; returns a new object."""
    result = copy.deepcopy(obj)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = apply_delta(result[key], value)
        elif isinstance(value, list) and isinstance(result.get(key), list):
            result[key] = _apply_list(key, result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _apply_list(field: str, current: list[Any], patch: list[Any]) -> list[Any]:
    if not all(isinstance(i, dict) for i in current + patch):
        return copy.deepcopy(patch)  # lists of plain values are replaced whole
    mk = _merge_key(field, current + [{k: v for k, v in p.items() if k != DELETE} for p in patch])
    if mk is None:
        return copy.deepcopy(patch)
    out = copy.deepcopy(current)
    for item in patch:
        index = next((i for i, cur in enumerate(out) if cur.get(mk) == item[mk]), None)
        if item.get(DELETE) == "delete":
            if index is not None:
                out.pop(index)
        elif index is None:
            out.append(copy.deepcopy(item))
        else:
            out[index] = apply_delta(out[index], item)
    return out


def restrict(patch: dict[str, Any], mask: dict[str, Any]) -> dict[str, Any]:
    """The part of `patch` that touches paths `mask` touches (both strategic merge
    patches). Used by undo so a retry restores only what the fix changed."""
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in mask:
            continue
        scope = mask[key]
        if isinstance(value, dict) and isinstance(scope, dict):
            sub = restrict(value, scope)
            if sub:
                out[key] = sub
        elif isinstance(value, list) and isinstance(scope, list):
            sub_list = _restrict_list(key, value, scope)
            if sub_list:
                out[key] = sub_list
        else:
            out[key] = copy.deepcopy(value)
    return out


def _restrict_list(field: str, items: list[Any], scope: list[Any]) -> list[Any]:
    plain = [
        {k: v for k, v in i.items() if k != DELETE} for i in items + scope if isinstance(i, dict)
    ]
    mk = _merge_key(field, plain) if len(plain) == len(items) + len(scope) else None
    if mk is None:
        return copy.deepcopy(items)  # the fix replaced this list whole
    scope_by = {s.get(mk): s for s in scope}
    out: list[Any] = []
    for item in items:
        match = scope_by.get(item.get(mk))
        if match is None:
            continue
        if item.get(DELETE) or match.get(DELETE):
            out.append(copy.deepcopy(item))
            continue
        sub = restrict(
            {k: v for k, v in item.items() if k != mk}, {k: v for k, v in match.items() if k != mk}
        )
        if sub:
            out.append({mk: item[mk], **sub})
    return out
