"""Small text helpers shared by templates, search, memory and grouping (no model calls)."""

from __future__ import annotations

import re

_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ][\d:.,]+(Z|[+-]\d{2}:?\d{2})?\b"), "<TS>"),
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
        "<UUID>",
    ),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<HEX>"),
    (re.compile(r"\b[0-9a-f]{12,}\b", re.I), "<HEX>"),
    (re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+)*-[a-f0-9]{8,10}-[a-z0-9]{5}\b"), "<POD>"),
    (re.compile(r"\b\d+(?:\.\d+)?(?:ms|s|m|h|Mi|Gi|Ki|MB|GB|KB|B|%)\b"), "<NUM>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<NUM>"),
)
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]*|<[A-Z]+>")


def mask(line: str) -> str:
    """Replace variable parts (timestamps, ids, numbers) with placeholders."""
    out = line
    for pattern, repl in _MASKS:
        out = pattern.sub(repl, out)
    return out


def strip_log_prefix(line: str) -> str:
    """Drop a leading timestamp/level so templates group on the message."""
    line = line.strip()
    line = re.sub(r"^\{?\s*\"?(time|ts|timestamp)\"?\s*[:=]\s*\"?[^\" ,]+\"?,?\s*", "", line)
    line = re.sub(r"^\d{4}-\d{2}-\d{2}[T ][\d:.,]+(Z|[+-]\d{2}:?\d{2})?\s*", "", line)
    line = re.sub(
        r"^\[?(TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\]?[:\s]+", "", line, flags=re.I
    )
    return line


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text)]


def clip(text: str, n: int = 500) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


ERROR_WORDS = re.compile(
    r"\b(error|err|exception|panic|fatal|fail(ed|ure)?|refused|timeout|timed out|unavailable|"
    r"denied|oom|killed|traceback|unhandled|cannot|could not|invalid|not found|no such)\b",
    re.I,
)


def looks_like_error(line: str) -> bool:
    return bool(ERROR_WORDS.search(line))
