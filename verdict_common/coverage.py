"""How a cause set's coverage is worded for people (report, postmortem, approval page).

`coverage_level` is a target averaged over calibration draws. When the verdict also holds
`coverage_interval` (see contracts/verdict.schema.json), the sentence adds the range the one frozen
calibration likely achieves, so a small calibration set doesn't read as a guarantee:
"target 90%; with 30 calibration cases, actual coverage is likely between 80% and 97%".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def interval_of(interval: Any) -> tuple[float, float, int] | None:
    """(low, high, n_calibration) from a verdict's `coverage_interval`, or None if absent or
    malformed (then only the target is shown)."""
    if not isinstance(interval, Mapping):
        return None
    low, high, n = interval.get("low"), interval.get("high"), interval.get("n_calibration")
    nums = (low, high)
    if any(isinstance(x, bool) or not isinstance(x, int | float) for x in nums):
        return None
    if isinstance(n, bool) or not isinstance(n, int) or n < 1 or not 0 <= low <= high <= 1:
        return None
    return float(low), float(high), n


def interval_text(interval: Any) -> str | None:
    """ "with 30 calibration cases, actual coverage is likely between 80% and 97%", or None."""
    parsed = interval_of(interval)
    if parsed is None:
        return None
    low, high, n = parsed
    cases = "case" if n == 1 else "cases"
    likely = f"actual coverage is likely between {low:.0%} and {high:.0%}"
    return f"with {n} calibration {cases}, {likely}"


def coverage_text(level: float, interval: Any = None) -> str:
    """ "target 90%", plus "; <interval_text>" when the verdict holds a coverage interval."""
    target = f"target {level:.0%}"
    extra = interval_text(interval)
    return f"{target}; {extra}" if extra else target
