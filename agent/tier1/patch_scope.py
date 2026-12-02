"""What a Tier 1 patch may change, checked on parsed YAML before and after applying it.

A line check can't see which object a hunk sits in, and misses fields it doesn't list (review
of 2026-12-01: a ConfigMap edit in the target's file, `command`, `hostPort`). So the patch is
applied to a temp copy and every document is compared:
- no object may be added or removed, and only the target object may change;
- inside the target, every changed path must fall under the allowlist for its kind;
- an image may change only for `bad_image_tag`, and only its tag (same repository);
- no env value may start coming from a Secret.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import yaml

WILD = "*"  # matches one list item selected by name
CONTAINER = ("spec", "template", "spec", "containers", WILD)
ALLOWED: dict[str, tuple[tuple[str, ...], ...]] = {
    "Deployment": (
        (*CONTAINER, "resources"),
        (*CONTAINER, "env"),
        (*CONTAINER, "readinessProbe"),
        (*CONTAINER, "livenessProbe"),
        (*CONTAINER, "startupProbe"),
        ("spec", "strategy"),
        ("spec", "paused"),
        ("spec", "template", "metadata", "labels"),
        ("spec", "template", "metadata", "annotations"),
    ),
    "Service": (("spec", "selector"),),
    "ConfigMap": (("data",),),
    "NetworkPolicy": (
        ("spec", "ingress"),
        ("spec", "egress"),
        ("spec", "podSelector"),
        ("spec", "policyTypes"),
    ),
}
IMAGE = (*CONTAINER, "image")

Path_ = tuple[str, ...]


def _docs(text: str) -> dict[tuple[str, str], dict[str, Any]] | None:
    try:
        docs = [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]
    except yaml.YAMLError:
        return None
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for d in docs:
        key = (str(d.get("kind")), str((d.get("metadata") or {}).get("name")))
        if key in out:
            return None  # duplicate objects: refuse to reason about it
        out[key] = d
    return out


def _named(items: list[Any]) -> dict[str, Any] | None:
    if not all(isinstance(i, dict) and "name" in i for i in items):
        return None
    by = {str(i["name"]): i for i in items}
    return by if len(by) == len(items) else None


def changed_paths(a: Any, b: Any, prefix: Path_ = ()) -> list[Path_]:
    """Paths where `a` and `b` differ. Lists of named dicts are matched by name ([name=x])."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[Path_] = []
        for k in sorted(set(a) | set(b), key=str):
            if a.get(k, _MISSING) != b.get(k, _MISSING):
                out += changed_paths(a.get(k, _MISSING), b.get(k, _MISSING), (*prefix, str(k)))
        return out
    if isinstance(a, list) and isinstance(b, list):
        na, nb = _named(a), _named(b)
        if na is not None and nb is not None and set(na) == set(nb):
            out = []
            for name in sorted(na):
                out += changed_paths(na[name], nb[name], (*prefix, f"[name={name}]"))
            return out
    return [] if a == b else [prefix]


_MISSING = object()


def _matches(path: Path_, allowed: Path_) -> bool:
    if len(path) < len(allowed):
        return False
    return all(
        want == got or (want == WILD and got.startswith("[name="))
        for want, got in zip(allowed, path, strict=False)
    )


def _image_ok(before: dict[str, Any], after: dict[str, Any], path: Path_) -> bool:
    def get(doc: Any) -> Any:
        node = doc
        for step in path:
            if step.startswith("[name="):
                node = (_named(node) or {}).get(step[6:-1]) if isinstance(node, list) else None
            else:
                node = node.get(step) if isinstance(node, dict) else None
        return node

    old, new = get(before), get(after)
    if not (isinstance(old, str) and isinstance(new, str)):
        return False
    return old.rsplit(":", 1)[0] == new.rsplit(":", 1)[0] and "@" not in new


def check_target(
    before: dict,
    after: dict,
    kind: str,
    cause_label: str | None,
    allowed: tuple[tuple[str, ...], ...] | None = None,
) -> list[str]:
    paths = changed_paths(before, after)
    if not paths:
        return ["patch changes nothing in the target object"]
    problems = []
    for p in paths:
        if any(_matches(p, a) for a in (allowed if allowed is not None else ALLOWED.get(kind, ()))):
            continue
        if cause_label == "bad_image_tag" and _matches(p, IMAGE) and _image_ok(before, after, p):
            continue
        problems.append(f"change at {'.'.join(p) or '<root>'} is not allowed for {kind}")
    if _secret_refs(after) - _secret_refs(before):
        problems.append("patch adds a secret reference (secretKeyRef/secretRef)")
    return problems


def _secret_refs(node: Any) -> Counter[str]:
    """Every secretKeyRef / secretRef value in a document, as canonical JSON (a multiset)."""
    found: Counter[str] = Counter()
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("secretKeyRef", "secretRef"):
                found[json.dumps(v, sort_keys=True)] += 1
            found += _secret_refs(v)
    elif isinstance(node, list):
        for item in node:
            found += _secret_refs(item)
    return found


def check_files(
    before: dict[str, str], after: dict[str, str], target: str, cause_label: str | None
) -> list[str]:
    kind, _, name = target.split("/")
    problems: list[str] = []
    for rel in sorted(before):
        old, new = _docs(before[rel]), _docs(after.get(rel, ""))
        if old is None or new is None:
            problems.append(f"{rel}: YAML could not be parsed before/after the patch")
            continue
        if set(old) != set(new):
            problems.append(f"{rel}: adds or removes an object")
            continue
        for key in sorted(old):
            if old[key] == new[key]:
                continue
            if key != (kind, name):
                problems.append(f"{rel}: changes {key[0]}/{key[1]}, which is not the target")
            else:
                problems += [
                    f"{rel}: {p}" for p in check_target(old[key], new[key], kind, cause_label)
                ]
    return problems
