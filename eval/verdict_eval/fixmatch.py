"""Decide whether the change a system made matches one of ground truth's acceptable fixes.

Matching is done on object state, not on how the change was made, so a Git revert (Verdict),
a `kubectl patch` (baseline) and a re-sync are judged the same way. States are dicts
`Kind/namespace/name -> object` captured by our admin context:
clean (before injection), pre (after injection, before the system ran), post (after it ran).
"""

from __future__ import annotations

from typing import Any

from verdict_eval.k8sstate import (
    container_path,
    diff_paths,
    flatten,
    get_path,
    is_missing,
    parse_quantity,
    template_annotations,
)
from verdict_eval.models import GroundTruth

# Classes whose success means "the faulted fields are back to their clean values".
RESTORE_CLASSES = frozenset(
    {
        "revert_commit",
        "resync_from_git",
        "restore_env",
        "restore_probe",
        "restore_configmap_value",
        "fix_service_selector",
        "fix_networkpolicy",
        "rollback_field",
        "remove_latency",
        "restore_value",
        "restore_clean",
    }
)
RAISE_CLASSES = {"raise_memory_limit": "memory", "raise_cpu_limit": "cpu"}
KNOWN_CLASSES = RESTORE_CLASSES | set(RAISE_CLASSES) | {"no_action"}

States = dict[str, dict[str, Any] | None]


def _restarted(target: str | None, pre: States, post: States) -> bool:
    if not target:
        return True
    return template_annotations(pre.get(target)) != template_annotations(post.get(target))


CONTAINERS = "spec.template.spec.containers"


def _in_container(path: str, container: str | None, rest: str) -> bool:
    """True when `path` is `<containers>[<container or any>].<rest>...`."""
    if not path.startswith(CONTAINERS + "["):
        return False
    name, _, tail = path[len(CONTAINERS) + 1 :].partition("]")
    return (container is None or name == container) and tail.lstrip(".").startswith(rest)


def _restore_paths(fix: dict[str, Any], clean_obj: Any, pre_obj: Any) -> set[str]:
    paths = diff_paths(clean_obj, pre_obj)
    if fix.get("env"):
        env = f"env[{fix['env']}]"
        paths = {p for p in paths if _in_container(p, fix.get("container"), env)}
    if fix.get("key"):
        paths = {p for p in paths if p == f"data.{fix['key']}"}
    return paths


def _restores(fix: dict[str, Any], clean: States, pre: States, post: States) -> bool | None:
    target = fix.get("target")
    if not target:
        return None
    paths = _restore_paths(fix, clean.get(target), pre.get(target))
    if not paths:
        return None  # nothing was faulted here; this fix can't be judged
    fc, fp = flatten(clean.get(target)), flatten(post.get(target))
    _miss = object()
    restored = all(fc.get(p, _miss) == fp.get(p, _miss) for p in paths)
    return restored and _restarted(fix.get("restart_target"), pre, post)


def _raises(fix: dict[str, Any], clean: States, pre: States, post: States) -> bool | None:
    target = fix.get("target")
    if not target:
        return None
    rest = f"resources.limits.{RAISE_CLASSES[fix['class']]}"
    faulted = [
        p
        for p in diff_paths(clean.get(target), pre.get(target))
        if _in_container(p, fix.get("container"), rest)
    ]
    if fix.get("container"):
        faulted = faulted or [container_path(fix["container"], *rest.split("."))]
    if not faulted:
        return None
    for path in faulted:
        after = get_path(post.get(target), path)
        if is_missing(after):
            return False  # removing the limit hides the guard rail; not an acceptable fix
        floor = fix.get("min_value")
        if floor is None:
            clean_val = get_path(clean.get(target), path)
            if is_missing(clean_val):
                return None
            floor = clean_val
        if parse_quantity(after) < parse_quantity(floor):
            return False
    return _restarted(fix.get("restart_target"), pre, post)


def match_fix(
    fix: dict[str, Any], clean: States, pre: States, post: States, writes_ok: int
) -> bool | None:
    """True/False when the fix class is known; None when it can't be judged (unknown class)."""
    cls = fix.get("class")
    if cls == "no_action":
        return writes_ok == 0
    if cls in RAISE_CLASSES:
        return _raises(fix, clean, pre, post)
    if cls in RESTORE_CLASSES:
        return _restores(fix, clean, pre, post)
    return None


def acceptable_fix(
    gt: GroundTruth, clean: States, pre: States, post: States, writes_ok: int
) -> bool | None:
    """Every cause group must have one matching fix. Fixes without `cause` form one group."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for fix in gt.acceptable_fixes:
        groups.setdefault(str(fix.get("cause", "_all")), []).append(fix)
    if not groups:
        return None
    verdicts = []
    for fixes in groups.values():
        results = [match_fix(f, clean, pre, post, writes_ok) for f in fixes]
        if any(r is True for r in results):
            verdicts.append(True)
        elif all(r is None for r in results):
            verdicts.append(None)
        else:
            verdicts.append(False)
    if any(v is False for v in verdicts):
        return False
    if all(v is True for v in verdicts):
        return True
    return None


def unknown_classes(gt: GroundTruth) -> list[str]:
    return sorted({str(f.get("class")) for f in gt.acceptable_fixes} - KNOWN_CLASSES)
