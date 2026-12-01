"""Find a Deployment in platform/manifests and raise one container's memory limit.

The edit is a single-line text change (YAML is never re-dumped), so the unified diff
is minimal and `git apply` takes it against the real file.
"""

from __future__ import annotations

import difflib
import io
import os
import re
import subprocess
import tarfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

QUANTITY = re.compile(r"^(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|Pi|Ei|k|M|G|T|P|E)?$")
PATCH_PREFIX = "platform/manifests"
_DOC_SEPARATOR = re.compile(r"^---\s*$")
_KEY = re.compile(r"^(\s*)(-\s+)?([A-Za-z_][\w.-]*):\s*(.*?)\s*$")


@dataclass(frozen=True)
class PatchResult:
    patch: str
    file: str  # path relative to the manifests root
    old: str
    new: str


def scale_quantity(value: str, factor: int) -> str:
    """Multiply a Kubernetes memory quantity, keeping its unit: ('96Mi', 2) -> '192Mi'."""
    match = QUANTITY.fullmatch(value.strip().strip("'\""))
    if not match:
        raise ValueError(f"unsupported memory quantity {value!r}")
    number = Decimal(match.group(1)) * factor
    text = str(number.normalize()) if number != number.to_integral() else str(int(number))
    return text + (match.group(2) or "")


def _documents(text: str) -> list[tuple[int, int]]:
    """(start, end) line ranges of each YAML document in `text`."""
    lines = text.splitlines(keepends=True)
    bounds, start = [], 0
    for i, line in enumerate(lines):
        if _DOC_SEPARATOR.match(line):
            bounds.append((start, i))
            start = i + 1
    bounds.append((start, len(lines)))
    return bounds


def _is_target(doc: object, namespace: str, deployment: str) -> bool:
    if not isinstance(doc, dict) or doc.get("kind") != "Deployment":
        return False
    meta = doc.get("metadata") or {}
    return meta.get("name") == deployment and meta.get("namespace") in (None, namespace)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block_end(lines: list[str], start: int, end: int, parent_indent: int) -> int:
    """First line after `start` whose indentation is <= parent_indent (blank lines skipped)."""
    for i in range(start + 1, end):
        if lines[i].strip() and _indent(lines[i]) <= parent_indent:
            return i
    return end


def _find_limit_line(lines: list[str], start: int, end: int, container: str) -> int | None:
    """Index of `memory:` under `resources.limits` of the named container, or None."""
    for i in range(start, end):
        m = _KEY.match(lines[i])
        if not (m and m.group(2) and m.group(3) == "name" and m.group(4).strip("'\"") == container):
            continue
        item_end = _block_end(lines, i, end, _indent(lines[i]))
        for j in range(i + 1, item_end):
            k = _KEY.match(lines[j])
            if k and k.group(3) == "limits" and not k.group(4):
                limits_end = _block_end(lines, j, item_end, _indent(lines[j]))
                for n in range(j + 1, limits_end):
                    mem = _KEY.match(lines[n])
                    if mem and mem.group(3) == "memory" and mem.group(4):
                        return n
        return None
    return None


def _edit(path: Path, namespace: str, deployment: str, container: str, factor: int):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    for start, end in _documents(text):
        try:
            doc = yaml.safe_load("".join(lines[start:end]))
        except yaml.YAMLError:
            continue
        if not _is_target(doc, namespace, deployment):
            continue
        index = _find_limit_line(lines, start, end, container)
        if index is None:
            return None
        old = _KEY.match(lines[index]).group(4)
        try:
            new = scale_quantity(old, factor)
        except ValueError:  # e.g. a trailing comment or an unusual unit: let a human decide
            return None
        edited = list(lines)
        edited[index] = lines[index].replace(old, new, 1)
        return lines, edited, old.strip("'\""), new
    return None


def double_memory_limit(
    manifests_root: Path, namespace: str, deployment: str, container: str, factor: int = 2
) -> PatchResult | None:
    """Patch raising the container's memory limit by `factor`; None if not found."""
    for path in sorted(manifests_root.rglob("*.y*ml")):
        result = _edit(path, namespace, deployment, container, factor)
        if result is None:
            continue
        before, after, old, new = result
        rel = path.relative_to(manifests_root).as_posix()
        label = f"{PATCH_PREFIX}/{rel}"
        diff = difflib.unified_diff(before, after, fromfile=f"a/{label}", tofile=f"b/{label}")
        return PatchResult(patch="".join(diff), file=rel, old=old, new=new)
    return None


def manifests_at(commit: str, repo: Path, dest: Path) -> Path | None:
    """Export platform/manifests as of `commit` into dest; None if the commit is unknown.

    During an incident the faulted manifests live on P2's run branch, not at the
    checkout's HEAD; the incident records that commit as cluster.manifests_head.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", commit, PATCH_PREFIX],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        tar.extractall(dest, filter="data")
    root = dest / PATCH_PREFIX
    return root if root.exists() else None


def run_id_for(run_dir: Path) -> str:
    """Run id for run-log lines: $VERDICT_RUN_ID (set by make e2e), else the folder name if it
    is a run id, else a new one."""
    from verdict_common.ids import is_valid_id, new_id

    env = os.environ.get("VERDICT_RUN_ID")
    if env and is_valid_id(env):
        return env
    return (
        run_dir.name
        if run_dir.name.startswith("run-") and is_valid_id(run_dir.name)
        else new_id("run")
    )
