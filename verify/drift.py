"""Is the live state of some objects what Git HEAD says it should be?

Uses `kubectl diff --server-side` with the sync field manager: the API server computes
what applying HEAD would change. An empty diff means no drift. A fix applied with
`kubectl patch` but never committed shows up here, so it can't count as done.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from verify.config import COMMIT_ANNOTATION, FIELD_MANAGER
from verify.gitops import ObjKey, render
from verify.kube import Kube, get_object

# Diff lines that change on every sync or every write and say nothing about drift.
_NOISE = ("generation:", "resourceVersion:", "managedFields", COMMIT_ANNOTATION, "uid:")


# Objects Kubernetes creates in every namespace by itself; never in Git, never drift.
SYSTEM_NAMES = frozenset({"kube-root-ca.crt"})
SYSTEM_OBJECTS: frozenset[ObjKey] = frozenset()


@dataclass(frozen=True)
class DriftReport:
    key: ObjKey
    in_git: bool
    drifted: bool
    lines: tuple[str, ...]


def _meaningful(diff_text: str) -> list[str]:
    lines = []
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")) or not line.startswith(("+", "-")):
            continue
        if any(token in line for token in _NOISE):
            continue
        lines.append(line)
    return lines


def _with_live_stamp(desired: dict[str, Any], live: dict[str, Any] | None) -> dict[str, Any]:
    """Carry the live verdict/commit stamp over so it doesn't show up as a change."""
    obj = copy.deepcopy(desired)
    stamp = ((live or {}).get("metadata", {}).get("annotations") or {}).get(COMMIT_ANNOTATION)
    if stamp:
        obj.setdefault("metadata", {}).setdefault("annotations", {})[COMMIT_ANNOTATION] = stamp
    return obj


def check_drift(keys: Iterable[ObjKey], repo: Path, kube: Kube | None = None) -> list[DriftReport]:
    kube = kube or Kube()
    rendered = render(repo, "HEAD").objects
    reports = []
    for key in sorted(set(keys)):
        desired = rendered.get(key)
        live = get_object(kube, key[0], key[1], key[2])
        if desired is None:
            if live is None or key in SYSTEM_OBJECTS or key[2] in SYSTEM_NAMES:
                reports.append(DriftReport(key, False, False, ("not in git; skipped",)))
            else:
                reports.append(DriftReport(key, False, True, ("exists live but not in Git",)))
            continue
        if live is None:
            reports.append(DriftReport(key, True, True, ("missing from the cluster",)))
            continue
        out = kube.run(
            [
                "diff",
                "--server-side",
                "--force-conflicts",
                f"--field-manager={FIELD_MANAGER}",
                "-f",
                "-",
            ],
            stdin=yaml.safe_dump(_with_live_stamp(desired, live)),
            check=False,
        )
        if out.returncode > 1:
            raise RuntimeError(f"kubectl diff for {key}: {out.stderr.strip()}")
        lines = _meaningful(out.stdout) if out.returncode == 1 else []
        reports.append(DriftReport(key, True, bool(lines), tuple(lines[:40])))
    return reports
