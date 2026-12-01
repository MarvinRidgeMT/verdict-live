"""Leak checks over a sample folder.

P4's leak check (via the Platform) covers family names and fault vocabulary.
This adds one check that is certain and cheap: no train variant id may appear
anywhere in a sample folder, in a file name or in file contents.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path

EXPECTED_FILES = frozenset(
    {"incident.json", "traces.json", "metrics.json", "timeline.json", "logs"}
)


def _term_pattern(terms: Iterable[str]) -> re.Pattern[str] | None:
    # Plain substring match: an id glued to other text ("xsim-oom-01y") still leaks.
    escaped = sorted((re.escape(t) for t in set(terms) if t), key=len, reverse=True)
    if not escaped:
        return None
    return re.compile("|".join(escaped), re.IGNORECASE)


def variant_id_findings(sample_dir: Path, variant_ids: Iterable[str]) -> list[str]:
    pattern = _term_pattern(variant_ids)
    findings: list[str] = []
    unexpected = sorted(p.name for p in sample_dir.iterdir() if p.name not in EXPECTED_FILES)
    if unexpected:
        findings.append(f"unexpected files in sample folder: {unexpected}")
    if pattern is None:
        return findings
    for path in sorted(sample_dir.rglob("*")):
        rel = path.relative_to(sample_dir)
        if m := pattern.search(str(rel)):
            findings.append(f"{rel}: file name contains variant id {m.group(0)!r}")
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            if m := pattern.search(text):
                findings.append(f"{rel}: contains variant id {m.group(0)!r}")
    return findings


def all_findings(
    sample_dir: Path, variant_ids: Iterable[str], platform_findings: Sequence[str]
) -> list[str]:
    return variant_id_findings(sample_dir, variant_ids) + [f"P4: {f}" for f in platform_findings]
