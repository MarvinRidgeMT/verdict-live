"""Readable progress output: step numbers, elapsed time, and pass/fail marks."""

from __future__ import annotations

import os
import sys
import time

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

OK = "✓"
FAIL = "✗"
WARN = "!"
SKIP = "-"


def _paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def green(text: str) -> str:
    return _paint(text, "32")


def red(text: str) -> str:
    return _paint(text, "31")


def yellow(text: str) -> str:
    return _paint(text, "33")


def bold(text: str) -> str:
    return _paint(text, "1")


def dim(text: str) -> str:
    return _paint(text, "2")


def mark(status: str) -> str:
    """Colored mark for a status: ok, fail, warn or skip."""
    return {
        "ok": green(OK),
        "fail": red(FAIL),
        "warn": yellow(WARN),
        "skip": dim(SKIP),
    }[status]


def fmt_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


class Clock:
    """Wall clock started when the command starts; prints `[+1m05s]` prefixes."""

    def __init__(self) -> None:
        self.start = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.start

    def stamp(self) -> str:
        return dim(f"[+{fmt_duration(self.elapsed())}]")


def line(text: str = "") -> None:
    print(text, flush=True)


def check_line(status: str, name: str, detail: str = "") -> None:
    detail_part = f"  {dim(detail)}" if detail else ""
    line(f"  {mark(status)} {name}{detail_part}")


def fix_lines(fix: str) -> None:
    """Print a (possibly multi-line) fix under a check, prefixed once with `fix:`."""
    for index, fix_line in enumerate(fix.strip().splitlines()):
        prefix = yellow("fix:") if index == 0 else "    "
        line(f"      {prefix} {fix_line}")
