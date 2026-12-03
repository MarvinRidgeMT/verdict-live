"""Turn the times people say or type into UTC ranges. Rules only (no model), so the same code
serves the SIE path and the ``VERDICT_SIE=off`` ablation.

The reference time is when the message was sent or the voice note recorded; ``tz`` is the
speaker's zone (from the manifest). "since about 2" at 14:20 means 14:00 today, "since 2:30"
said at 14:25 still means today (people round), anything further ahead means yesterday.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

FUTURE_TOLERANCE = timedelta(minutes=10)
PRECISION_ABOUT_S = 600
PRECISION_CLOCK_MIN_S = 120
PRECISION_BARE_HOUR_S = 900
PRECISION_NOW_S = 60

_UNIT = r"(?P<unit>min(?:ute)?s?|minat|hours?|hrs?|ghante|ghanta)"
_RELATIVE = re.compile(
    r"(?<![\w])(?P<qty>\d+|an?|a\s+few|a\s+couple\s+of|half\s+an?)\s*" + _UNIT + r"\s+ago\b",
    re.IGNORECASE,
)
_HINGLISH_AGO = re.compile(r"(?<![\w])(?P<qty>\d+)\s*" + _UNIT + r"\s+(?:pehle|pahle)\b", re.I)
_LAST = re.compile(
    r"(?:\bfor\s+)?(?:\bthe\s+)?\b(?:last|past)\s+(?:(?P<qty>\d+|an?|few)\s*)?" + _UNIT + r"\b",
    re.IGNORECASE,
)
_NOW = re.compile(r"\b(?:just|right)\s+now\b", re.IGNORECASE)
_BAJE = re.compile(
    r"(?<![\d:.])(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*baje(?:\s+se)?\b", re.IGNORECASE
)
_LEAD = r"(?:since|from|around|about|at|by|after|till|until|before|starting)"
_CLOCK = re.compile(
    rf"(?P<lead>\b{_LEAD}(?:\s+(?P<about>about|around|approx(?:imately)?|like|~))?\s+|~\s*)?"
    r"(?<![\d:.])(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?(?![\d%:])"
    r"(?:\s*(?P<ampm>[ap]\.?m\b\.?))?(?P<oclock>\s*o'?clock)?",
    re.IGNORECASE,
)
_ABOUT_WORDS = re.compile(r"\b(?:about|around|approx|like|ish)\b|~", re.IGNORECASE)


@dataclass(frozen=True)
class TimeRef:
    start: datetime | None
    end: datetime | None
    text: str
    precision_s: int
    span: tuple[int, int]


def _qty(raw: str | None) -> float:
    word = (raw or "1").lower().split()
    if word[0].isdigit():
        return float(word[0])
    if word[0] == "half":
        return 0.5
    if word[-1] == "few":
        return 5.0
    if word[-1] == "of":  # a couple of
        return 2.0
    return 1.0


def _delta(qty: float, unit: str) -> timedelta:
    if unit.lower().startswith(("h", "g")):
        return timedelta(hours=qty)
    return timedelta(minutes=qty)


def _relative_precision(match: re.Match[str], delta: timedelta) -> int:
    qty = (match.group("qty") or "").lower()
    if "few" in qty or qty.startswith("half"):
        return 300
    return 600 if delta >= timedelta(hours=1) else PRECISION_CLOCK_MIN_S


def _resolve_clock(
    hour: int, minute: int, ampm: str | None, ref: datetime, tz: ZoneInfo
) -> datetime:
    if ampm:
        pm = ampm.lower().startswith("p")
        hours = [hour % 12 + (12 if pm else 0)]
    elif hour == 12:
        hours = [12, 0]
    elif 0 < hour < 12:
        hours = [hour, hour + 12]
    else:
        hours = [hour]
    local = ref.astimezone(tz)
    limit = ref + FUTURE_TOLERANCE
    best: datetime | None = None
    for day in (local.date(), local.date() - timedelta(days=1)):
        for h in hours:
            moment = datetime.combine(day, time(h, minute), tz)
            if moment <= limit and (best is None or moment > best):
                best = moment
    assert best is not None  # yesterday is always in the past
    return best.astimezone(UTC)


def _clock_ok(m: re.Match[str]) -> bool:
    h = int(m.group("h"))
    if h > 23 or (m.group("ampm") and not 1 <= h <= 12):
        return False
    return bool(m.group("m") or m.group("ampm") or m.group("lead") or m.group("oclock"))


def _matches(text: str) -> list[tuple[int, int, str, re.Match[str]]]:
    found = []
    for name, pattern in (
        ("relative", _RELATIVE),
        ("relative", _HINGLISH_AGO),
        ("last", _LAST),
        ("now", _NOW),
        ("clock", _BAJE),
        ("clock", _CLOCK),
    ):
        for m in pattern.finditer(text):
            if name == "clock" and pattern is _CLOCK and not _clock_ok(m):
                continue
            found.append((m.start(), m.end(), name, m))
    found.sort(key=lambda f: (f[0], -(f[1] - f[0])))
    kept: list[tuple[int, int, str, re.Match[str]]] = []
    for item in found:
        if kept and item[0] < kept[-1][1]:
            continue  # overlaps an earlier, longer match
        kept.append(item)
    return kept


def find_time_expressions(text: str) -> list[tuple[int, int]]:
    """Character spans of every time expression in ``text``, left to right."""
    return [(s, e) for s, e, _, _ in _matches(text or "")]


def _build(kind: str, m: re.Match[str], ref: datetime, tz: ZoneInfo) -> TimeRef:
    span, said = (m.start(), m.end()), m.group(0)
    if kind == "now":
        return TimeRef(ref, None, said, PRECISION_NOW_S, span)
    if kind in ("relative", "last"):
        delta = _delta(_qty(m.group("qty")), m.group("unit"))
        precision = _relative_precision(m, delta)
        end = ref if kind == "last" else None
        return TimeRef(ref - delta, end, said, precision, span)
    hour, minute = int(m.group("h")), int(m.group("m") or 0)
    ampm = m.groupdict().get("ampm")
    start = _resolve_clock(hour, minute, ampm, ref, tz)
    if _ABOUT_WORDS.search(said):
        precision = PRECISION_ABOUT_S
    elif m.group("m"):
        precision = PRECISION_CLOCK_MIN_S
    else:
        precision = PRECISION_BARE_HOUR_S
    return TimeRef(start, None, said, precision, span)


def normalize_all(text: str, ref: datetime, tz: ZoneInfo) -> list[TimeRef]:
    if ref.tzinfo is None:
        raise ValueError("reference time must carry a time zone")
    return [_build(kind, m, ref, tz) for _, _, kind, m in _matches(text or "")]


def normalize(text: str, ref: datetime, tz: ZoneInfo) -> TimeRef | None:
    """The first time expression in ``text`` as UTC, or None when there is none."""
    refs = normalize_all(text, ref, tz)
    return refs[0] if refs else None
