"""Citation check: every sentence in Summary and sections 2-5 must cite a known evidence id.

Runs on the rendered Markdown before anything is written; the CLI exits 1 if it finds a
problem. A sentence that says a value is "unknown" needs no citation (it claims no fact).
Fenced code (the fix diff) and table header rows are skipped; each timeline row is one unit.
Text in curly quotes (alert annotations, human messages) is quoted input and is never split.
"""

from __future__ import annotations

import re

CHECKED_SECTIONS = frozenset({1, 2, 3, 4, 5})
EVIDENCE_ID = re.compile(r"\bev-[0-9a-f]{12}\b")
_SECTION = re.compile(r"^## (\d+)\.")
_TABLE_SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")
_QUOTED = re.compile(r"“[^”]*”|`[^`]*`")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_BULLET = re.compile(r"^\s*(?:[-*>]|\d+\.)\s+")


class CitationError(ValueError):
    """The postmortem has sentences without (known) evidence ids."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("citation check failed:\n" + "\n".join(f"  {p}" for p in problems))


def _units(lines: list[str]):
    """Yield (section, line number, text) for every checkable unit."""
    section, in_code = None, False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not stripped:
            continue
        if match := _SECTION.match(stripped):
            section = int(match.group(1))
            continue
        if section not in CHECKED_SECTIONS or stripped.startswith("#"):
            continue
        if stripped.startswith("|"):
            is_header = i + 1 < len(lines) and _TABLE_SEPARATOR.match(lines[i + 1].strip())
            if not (_TABLE_SEPARATOR.match(stripped) or is_header):
                yield section, i + 1, stripped
            continue
        for sentence in sentences(_BULLET.sub("", stripped)):
            yield section, i + 1, sentence


def sentences(text: str) -> list[str]:
    """Split on sentence ends, never inside quoted spans (masked to the same length)."""
    masked = _QUOTED.sub(lambda m: "Q" * len(m.group(0)), text)
    bounds = [0] + [x for m in _SENTENCE_END.finditer(masked) for x in (m.start(), m.end())]
    bounds.append(len(text))
    parts = (text[bounds[k] : bounds[k + 1]] for k in range(0, len(bounds), 2))
    return [p for p in parts if any(ch.isalnum() for ch in p)]


def check(markdown: str, known_ids: set[str]) -> list[str]:
    """Problems found (empty list = OK)."""
    problems = []
    for section, line_no, text in _units(markdown.splitlines()):
        ids = EVIDENCE_ID.findall(text)
        if not ids and "unknown" not in text.lower():
            problems.append(f"section {section}, line {line_no}: no evidence id: {text!r}")
        for evidence_id in ids:
            if evidence_id not in known_ids:
                problems.append(
                    f"section {section}, line {line_no}: unknown evidence id {evidence_id} "
                    "(not in runlog.jsonl)"
                )
    return problems


def enforce(markdown: str, known_ids: set[str]) -> None:
    problems = check(markdown, known_ids)
    if problems:
        raise CitationError(problems)
