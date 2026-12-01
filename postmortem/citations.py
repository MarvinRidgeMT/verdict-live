"""Citation check: every sentence in Summary and sections 2-5 must cite a known evidence id.

Runs on the rendered Markdown before anything is written; the CLI exits 1 if it finds a
problem. Rules:
- A sentence of the exact form `<Label>: unknown.` or `<Label>: unknown (<reason, no digits>).`
  needs no citation: it claims no fact. Any other text containing "unknown" does.
- Quoted input (curly quotes, backticks) is masked first: it is never split into sentences, and
  an evidence id inside quotes does not count as a citation.
- Fenced code (the fix diff) and table header rows are skipped; each timeline row is one unit.
"""

from __future__ import annotations

import re

CHECKED_SECTIONS = frozenset({1, 2, 3, 4, 5})
EVIDENCE_ID = re.compile(r"\bev-[0-9a-f]{12}\b")
_SECTION = re.compile(r"^## (\d+)\.")
_TABLE_SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")
_QUOTED = re.compile(r"\u201c[^\u201d]*\u201d|`[^`]*`")
_FENCE = re.compile(r"^(`{3,})")
_UNKNOWN_ONLY = re.compile(r"^[A-Za-z][A-Za-z0-9 _/-]*: unknown(?: \([^()0-9]*\))?\.?$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_BULLET = re.compile(r"^\s*(?:[-*>]|\d+\.)\s+")


class CitationError(ValueError):
    """The postmortem has sentences without (known) evidence ids."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("citation check failed:\n" + "\n".join(f"  {p}" for p in problems))


def _units(lines: list[str]):
    """Yield (section, line number, text) for every checkable unit."""
    section, fence = None, ""
    for i, line in enumerate(lines):
        stripped = line.strip()
        if match := _FENCE.match(stripped):
            ticks = match.group(1)
            if not fence:
                fence = ticks
            elif stripped == ticks and len(ticks) >= len(fence):
                fence = ""  # CommonMark: closes only with an equal or longer bare fence
            continue
        if fence or not stripped:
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


def mask_quotes(text: str) -> str:
    """Replace quoted spans with spaces-free filler of the same length."""
    return _QUOTED.sub(lambda m: "\u2591" * len(m.group(0)), text)


def sentences(text: str) -> list[str]:
    """Split on sentence ends, never inside quoted spans."""
    masked = mask_quotes(text)
    bounds = [0] + [x for m in _SENTENCE_END.finditer(masked) for x in (m.start(), m.end())]
    bounds.append(len(text))
    parts = (text[bounds[k] : bounds[k + 1]] for k in range(0, len(bounds), 2))
    return [p for p in parts if any(ch.isalnum() for ch in p)]


def check(markdown: str, known_ids: set[str]) -> list[str]:
    """Problems found (empty list = OK)."""
    problems = []
    for section, line_no, text in _units(markdown.splitlines()):
        masked = mask_quotes(text)
        ids = EVIDENCE_ID.findall(masked)
        if not ids and not _UNKNOWN_ONLY.match(masked.strip()):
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
