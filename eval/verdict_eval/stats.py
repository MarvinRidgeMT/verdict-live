"""Aggregation with bootstrap intervals clustered by variant, and paired head-to-head differences.

Repeats of one variant are not independent, so the unit of resampling is the variant: take each
variant's mean over its repeats, resample variants with replacement, average. The head-to-head
pairs systems by variant: d_v = mean_A(v) - mean_B(v), then the same bootstrap over d_v.
Percentile intervals; the effective sample size is the number of variants, not runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class Estimate:
    mean: float
    lo: float
    hi: float
    n_variants: int
    n_runs: int
    median: float | None = None  # median of variant means (report beside mean for skewed metrics)

    def as_dict(self) -> dict[str, Any]:
        return {
            "mean": self.mean,
            "lo": self.lo,
            "hi": self.hi,
            "median": self.median,
            "n_variants": self.n_variants,
            "n_runs": self.n_runs,
        }


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    return float(value)


def group_by_variant(rows: list[dict[str, Any]], metric: str) -> dict[str, list[float | None]]:
    out: dict[str, list[float | None]] = {}
    for row in rows:
        out.setdefault(row["variant_id"], []).append(_to_float(row.get(metric)))
    return out


def _variant_means(by_variant: dict[str, list[Any]]) -> tuple[dict[str, float], int]:
    means, n_runs = {}, 0
    for v, values in by_variant.items():
        kept = [x for x in (_to_float(y) for y in values) if x is not None]
        if kept:
            means[v] = float(np.mean(kept))
            n_runs += len(kept)
    return means, n_runs


def _bootstrap(values: np.ndarray, B: int, seed: int, ci: float) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(values), size=(B, len(values)))
    boot = values[idx].mean(axis=1)
    alpha = (1 - ci) / 2
    lo, hi = np.quantile(boot, [alpha, 1 - alpha])
    return float(lo), float(hi)


def clustered_bootstrap(
    by_variant: dict[str, list[Any]], B: int = 10_000, seed: int = 0, ci: float = 0.95
) -> Estimate | None:
    """Mean of variant means with a variant-clustered percentile interval. None if no data."""
    means, n_runs = _variant_means(by_variant)
    if not means:
        return None
    arr = np.array(list(means.values()))
    lo, hi = _bootstrap(arr, B, seed, ci)
    return Estimate(float(arr.mean()), lo, hi, len(arr), n_runs, float(np.median(arr)))


def paired_bootstrap(
    a: dict[str, list[Any]],
    b: dict[str, list[Any]],
    B: int = 10_000,
    seed: int = 0,
    ci: float = 0.95,
) -> Estimate | None:
    """Mean over shared variants of (A's variant mean - B's variant mean), with interval."""
    ma, na = _variant_means(a)
    mb, nb = _variant_means(b)
    shared = sorted(ma.keys() & mb.keys())
    if not shared:
        return None
    diffs = np.array([ma[v] - mb[v] for v in shared])
    lo, hi = _bootstrap(diffs, B, seed, ci)
    n_runs = sum(len(a[v]) + len(b[v]) for v in shared)
    return Estimate(float(diffs.mean()), lo, hi, len(shared), n_runs, float(np.median(diffs)))


def rule_of_three_upper(n: int) -> float:
    """Approximate 95% upper bound on a rate when 0 events were seen in n trials."""
    return 3.0 / n if n else 1.0
