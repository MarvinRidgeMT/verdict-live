"""Claim check (S4): every sentence in sections 1-6 cites known ids, and its numbers come from them.

Rules (docs/plans/anish-report.md, Task 2):
- Sections 1-6 are split into sentences; each timeline/verdict-box table row is one unit.
  Headings, bold-only label lines (`**What helped**`), table header rows and fenced code
  are skipped.
- Each unit needs at least one citation, and every cited id must be in `known_ids` (this run's
  run-log lines). A prose sentence cites with bracket groups `[ev-…, ev-…]` (not backslash-
  escaped); a table row cites with the ids in its last cell. Ids anywhere else, or inside
  quoted text (curly quotes, backticks, straight double quotes), do not count.
- Every number, timestamp, date or clock time in the unit (quoted text included: agent claims
  are quoted) must appear in the payload of one of the unit's cited ids, allowing for display
  rounding (`18.4%` matches 0.18412, `0.81` matches 0.8137).
- A unit of the exact form `<Label>: unknown.` / `<Label>: unknown (<reason, no digits>).`
  claims nothing and is exempt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

CHECKED_SECTIONS = frozenset({1, 2, 3, 4, 5, 6})
EVIDENCE_ID = re.compile(r"\bev-[0-9a-f]{12}\b")
_SECTION = re.compile(r"^## (\d+)\.")
_TABLE_SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")
_QUOTED = re.compile(r'“[^”]*”|`[^`]*`|"[^"]*"')
_CITATION = re.compile(r"(?<!\\)\[(ev-[0-9a-f]{12}(?:,\s*ev-[0-9a-f]{12})*)\]")
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_FENCE = re.compile(r"^(`{3,})")
_UNKNOWN_ONLY = re.compile(r"^[A-Za-z][A-Za-z0-9 _/'-]*: unknown(?: \([^()0-9]*\))?\.?$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_SUBHEADING = re.compile(r"^\*\*[^*]+\*\*$")  # a bold-only line is a label, like a heading
_BULLET = re.compile(r"^\s*(?:[-*>]|\d+\.)\s+")

# Word tokens: split on whitespace and punctuation that never sits inside a number or time.
_WORD_SPLIT = re.compile(r"[\s,;()\[\]{}“”\"'`|/=\\*_#!~]+")
# Code spans the report writes itself (cause labels, contracts, commits); escaped backticks
# from untrusted text (\`) never open one, so a number can't hide inside a fake code span.
_CODE_SPAN = re.compile(r"(?<!\\)`[^`]*(?<!\\)`")
# Every digit run inside a word is a number to check ("47times", "90-minute", "5-10", "1e5",
# "v1.2.3"): a number never escapes the check by sitting next to letters or punctuation.
_DIGITS = re.compile(r"(\d+)(?:\.(\d+))?(%)?")
_CLOCK_IN_TEXT = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?")
_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$"
)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK = re.compile(r"^\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?$")
_TOLERANCE = 1e-9


@dataclass(frozen=True)
class Failure:
    section: int
    sentence: str
    reason: str


@dataclass
class Found:
    """Numbers and times found in payloads (or in one sentence)."""

    values: set[float] = field(default_factory=set)
    instants: set[datetime] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    clocks: set[str] = field(default_factory=set)


def _to_ms(dt: datetime) -> datetime:
    utc = dt.astimezone(UTC)
    return utc.replace(microsecond=utc.microsecond // 1000 * 1000)


def _words(text: str) -> Iterator[str]:
    for word in _WORD_SPLIT.split(text):
        word = word.strip(".:!?")
        if word:
            yield word


def _parse_instant(word: str) -> datetime | None:
    if not _TIMESTAMP.match(word):
        return None
    try:
        dt = datetime.fromisoformat(word)
    except ValueError:
        return None
    return _to_ms(dt) if dt.tzinfo else None


def _scan_text(text: str, found: Found) -> None:
    for m in _CLOCK_IN_TEXT.finditer(text):  # "14:05" and "14:05:30" (and its "14:05")
        found.clocks.update({m.group(0), m.group(0)[:5].rstrip(":")})
    for word in _words(text):
        if (instant := _parse_instant(word)) is not None:
            found.instants.add(instant)
            found.dates.add(instant.date().isoformat())
            found.dates.add(word[:10])
        elif _DATE.match(word):
            found.dates.add(word)
        else:
            found.values.update(float(m.group(0).rstrip("%")) for m in _DIGITS.finditer(word))


def numbers_in(payloads: Iterable[Any]) -> Found:
    """Every number, instant, date and clock time in the given payload objects."""
    found = Found()

    def walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, int | float):
            found.values.add(float(node))
        elif isinstance(node, str):
            _scan_text(node, found)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list | tuple):
            for value in node:
                walk(value)
        else:
            _scan_text(json.dumps(node, default=str), found)

    for payload in payloads:
        walk(payload)
    return found


def _rounds_to(y: float, shown: float, decimals: int) -> bool:
    """Display rounding: `y` shown with `decimals` places. A whole number may round only from a
    value of at least 1, so "0 restarts" can't be backed by a ratio like 0.184."""
    if abs(y - shown) < _TOLERANCE:
        return True
    if decimals == 0 and abs(y) < 1:
        return False
    return abs(round(y, decimals) - shown) < _TOLERANCE


def _number_matches(match: re.Match[str], found: Found) -> bool:
    shown = float(match.group(1) + (f".{match.group(2)}" if match.group(2) else ""))
    decimals = len(match.group(2) or "")
    percent = match.group(3) == "%"
    return any(
        _rounds_to(y, shown, decimals) or (percent and _rounds_to(100 * y, shown, decimals))
        for y in found.values
    )


def _claimed(text: str) -> Iterator[tuple[str, str, Any]]:
    """(kind, shown, parsed) for every checkable token in a unit (ids removed first)."""
    for word in _words(_CODE_SPAN.sub(" ", EVIDENCE_ID.sub(" ", text))):
        if (instant := _parse_instant(word)) is not None:
            yield "time", word, instant
        elif _DATE.match(word):
            yield "date", word, word
        elif _CLOCK.match(word) and ":" in word:
            yield "time", word, word.rstrip("Z")
        else:
            for match in _DIGITS.finditer(word):
                yield "number", match.group(0), match


def _number_problem(text: str, ids: list[str], payloads: dict[str, list[Any]]) -> str | None:
    found = numbers_in(p for i in ids for p in payloads.get(i, []))
    cited = ", ".join(dict.fromkeys(ids))
    for kind, shown, parsed in _claimed(text):
        if kind == "number":
            ok = _number_matches(parsed, found)
        elif kind == "date":
            ok = parsed in found.dates
        elif isinstance(parsed, datetime):
            ok = parsed in found.instants
        else:  # clock time
            ok = parsed in found.clocks or any(
                i.strftime("%H:%M:%S").startswith(parsed) for i in found.instants
            )
        if not ok:
            return f"{kind} {shown} is not in the payload of {cited}"
    return None


def mask_quotes(text: str) -> str:
    """Replace quoted spans with same-length filler (no spaces, so no sentence breaks)."""
    return _QUOTED.sub(lambda m: "░" * len(m.group(0)), text)


def sentences(text: str) -> list[str]:
    """Split on sentence ends, never inside quoted spans."""
    masked = mask_quotes(text)
    bounds = [0] + [x for m in _SENTENCE_END.finditer(masked) for x in (m.start(), m.end())]
    bounds.append(len(text))
    parts = (text[bounds[k] : bounds[k + 1]] for k in range(0, len(bounds), 2))
    return [p.strip() for p in parts if any(ch.isalnum() for ch in p)]


def units(markdown: str) -> Iterator[tuple[int, str, bool]]:
    """(section, text, is_table_row) for every checkable unit in sections 1-6."""
    lines = markdown.splitlines()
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
        if (
            section not in CHECKED_SECTIONS
            or stripped.startswith("#")
            or _SUBHEADING.match(stripped)
        ):
            continue
        if stripped.startswith("|"):
            is_header = i + 1 < len(lines) and _TABLE_SEPARATOR.match(lines[i + 1].strip())
            if not (_TABLE_SEPARATOR.match(stripped) or is_header):
                yield section, stripped, True
            continue
        for sentence in sentences(_BULLET.sub("", stripped)):
            yield section, sentence, False


def citations(text: str, is_table_row: bool) -> list[str]:
    """The evidence ids a unit cites (see the module docstring for what counts)."""
    if is_table_row:
        cells = [c.strip() for c in _CELL_SPLIT.split(text.strip().strip("|"))]
        return EVIDENCE_ID.findall(cells[-1]) if cells else []
    groups = _CITATION.findall(mask_quotes(text))
    return [i for group in groups for i in EVIDENCE_ID.findall(group)]


def check(markdown: str, known_ids: set[str], payloads: dict[str, list[Any]]) -> list[Failure]:
    """Failures found (empty list = the report passes)."""
    failures = []
    for section, text, is_row in units(markdown):
        ids = citations(text, is_row)
        if not ids:
            # The summary (section 2) may be model-written: no exemption there.
            if section == 2 or not _UNKNOWN_ONLY.match(mask_quotes(text).strip()):
                failures.append(Failure(section, text, "no evidence id"))
            continue
        unknown = [i for i in ids if i not in known_ids]
        if unknown:
            reason = f"evidence id {unknown[0]} is not in this run's run log"
            failures.append(Failure(section, text, reason))
            continue
        if problem := _number_problem(text, ids, payloads):
            failures.append(Failure(section, text, problem))
    return failures
