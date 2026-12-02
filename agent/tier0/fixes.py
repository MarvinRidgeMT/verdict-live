"""Tier 0 fix kinds: turn confirmed facts into a minimal manifest edit (or a revert/resync).

Every function either returns the new text or raises FixError with a plain reason; the
caller steps down to Tier 1 on FixError. Nothing here guesses.
"""

from __future__ import annotations

import math
import re

from agent.tier0.manifests import ManifestDoc, replace_doc
from agent.tier0.quantity import MI


class FixError(RuntimeError):
    """The fix can't be made safely; step down to Tier 1."""


def oom_new_limit(
    *, current: int, peak: float, request: int, prev_good: int | None, ceiling: int
) -> int:
    """Spec: min(ceiling, max(2 x current, 1.5 x peak)), plus two floors (never below the
    request, never below the limit a window commit replaced), rounded up to whole Mi."""
    if current >= ceiling:
        raise FixError(f"current limit {current} is already at the ceiling {ceiling}")
    if not math.isfinite(peak) or peak < 0:
        peak = 0.0
    want = max(2 * current, 1.5 * peak, request, prev_good or 0)
    return min(ceiling, math.ceil(want / MI) * MI)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _container_block(lines: list[str], container: str) -> tuple[int, int]:
    """Line range of `- name: <container>` inside the pod template's `containers:` list."""
    in_containers, cont_indent = False, -1
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "containers:":
            in_containers, cont_indent = True, _indent(line)
            continue
        if (
            in_containers
            and stripped
            and _indent(line) <= cont_indent
            and not stripped.startswith("- ")
        ):
            in_containers = False
        if in_containers and re.fullmatch(rf"- name: ['\"]?{re.escape(container)}['\"]?", stripped):
            dash = _indent(line)
            end = i + 1
            while end < len(lines):
                nxt = lines[end]
                if nxt.strip() and (
                    _indent(nxt) < dash or (_indent(nxt) == dash and nxt.strip().startswith("- "))
                ):
                    break
                end += 1
            return i, end
    raise FixError(f"container {container!r} not found in the pod template")


def _section(lines: list[str], at: int, end: int) -> int:
    """End of the mapping that starts at line `at` (first later line indented <= it)."""
    ind = _indent(lines[at])
    j = at + 1
    while j < end and (not lines[j].strip() or _indent(lines[j]) > ind):
        j += 1
    return j


def set_memory_limit(doc: ManifestDoc, container: str, value: str) -> str:
    """New file text with the container's resources.limits.memory set to `value`."""
    lines = doc.lines
    c_start, c_end = _container_block(lines, container)
    res = next((i for i in range(c_start, c_end) if lines[i].strip() == "resources:"), None)
    if res is None:
        raise FixError("container has no resources block (limits.memory missing)")
    res_end = _section(lines, res, c_end)
    lim = next((i for i in range(res + 1, res_end) if lines[i].strip() == "limits:"), None)
    if lim is None:
        raise FixError("container has no limits.memory")
    lim_end = _section(lines, lim, res_end)
    mem = next((i for i in range(lim + 1, lim_end) if lines[i].strip().startswith("memory:")), None)
    if mem is None:
        raise FixError("container has no limits.memory")
    old = lines[mem]
    new_lines = list(lines)
    new_lines[mem] = f"{old[: _indent(old)]}memory: {value}\n"
    return replace_doc(doc, new_lines)
