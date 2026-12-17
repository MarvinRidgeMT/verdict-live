"""Hand cause probabilities to Abhinav's conformal step, or use a labelled stub until it lands.

Interface we call (agreed shape, see docs/agent/tier1.md):
    agent.evidence.conformal_set(scores: dict[str, float]) -> set[str]
where keys are "<cause_label>@<Kind/namespace/name>" and values are Tier 1 inclusion
probabilities. Until Abhinav calibrates on Tier 1 probabilities from train runs, the coverage
level is a target, not a guarantee: `calibrated` stays False.

Even when calibrated, the target is an average over calibration draws. With n calibration cases
the coverage of the one frozen calibration follows Beta(k, n + 1 - k), k = ceil((n+1)(1-alpha))
(Angelopoulos & Bates 2021, arXiv 2107.07511, "distribution of coverage"), so a calibrated
ConformalOut also carries that draw's 5-95% coverage range (`coverage_interval`).
"""

from __future__ import annotations

import importlib
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

CauseKey = tuple[str, str]  # (cause_label, target "Kind/namespace/name")
MAX_STUB_MEMBERS = 3
INTERVAL_QUANTILES = (0.05, 0.95)
_BISECT_STEPS = 100


@dataclass(frozen=True)
class ConformalOut:
    members: tuple[CauseKey, ...]
    coverage_level: float
    stub: bool
    calibrated: bool
    error: str = ""
    # Set only for a real calibration on Tier 1 probabilities (never for the stub): the number of
    # calibration scores and the 5-95% range of the coverage that calibration actually achieves.
    n_calibration: int | None = None
    coverage_interval: tuple[float, float] | None = None


def _binom_tail(n: int, k: int, x: float) -> float:
    """P(Binomial(n, x) >= k), which equals the Beta(k, n + 1 - k) CDF at x (log space, exact
    enough for any n a calibration file holds)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lx, l1x, lgn = math.log(x), math.log1p(-x), math.lgamma(n + 1)
    total = 0.0
    for j in range(k, n + 1):
        log_comb = lgn - math.lgamma(j + 1) - math.lgamma(n - j + 1)
        total += math.exp(log_comb + j * lx + (n - j) * l1x)
    return min(1.0, total)


def coverage_interval(
    n: int, alpha: float, lo: float = INTERVAL_QUANTILES[0], hi: float = INTERVAL_QUANTILES[1]
) -> tuple[float, float] | None:
    """The `lo` and `hi` quantiles of the coverage one split-conformal calibration of `n` scores
    achieves at level 1 - alpha: Beta(k, n + 1 - k) with k = ceil((n+1)(1-alpha)), the same rank
    evidence.conformal.quantile uses. None when there is no finite calibration to describe (n < 1,
    alpha outside (0, 1), or k > n: then q_hat is infinite and every set is "everything")."""
    if n < 1 or not 0.0 < alpha < 1.0 or not 0.0 < lo < hi < 1.0:
        return None
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        return None

    def quantile(p: float) -> float:
        low, high = 0.0, 1.0
        for _ in range(_BISECT_STEPS):
            mid = (low + high) / 2
            if _binom_tail(n, k, mid) < p:
                low = mid
            else:
                high = mid
        return (low + high) / 2

    return quantile(lo), quantile(hi)


def _interval_for(real: object, coverage: float) -> tuple[int | None, tuple[float, float] | None]:
    """n and the coverage range of the real step's frozen calibration, if it exposes one whose
    level matches the coverage we report (a mismatch would print a range for another target)."""
    cal = getattr(real, "calibration", None)
    n, alpha = getattr(cal, "n", None), getattr(cal, "alpha", None)
    if not isinstance(n, int) or not isinstance(alpha, int | float):
        return None, None
    if abs((1 - alpha) - coverage) > 1e-9:
        log.warning("calibration level %.3f != coverage %.3f: no interval", 1 - alpha, coverage)
        return n, None
    return n, coverage_interval(n, float(alpha))


def key_text(key: CauseKey) -> str:
    return f"{key[0]}@{key[1]}"


def _real_step() -> Callable[[dict[str, float]], set[str]] | None:
    try:
        module = importlib.import_module("agent.evidence")
    except ImportError:
        return None
    fn = getattr(module, "conformal_set", None)
    return fn if callable(fn) else None


def _stub(probs: dict[CauseKey, float], coverage: float, threshold: float) -> ConformalOut:
    ranked = sorted(probs.items(), key=lambda kv: (-kv[1], kv[0]))
    members = tuple(k for k, p in ranked if p >= threshold)[:MAX_STUB_MEMBERS]
    return ConformalOut(members, coverage, stub=True, calibrated=False)


def conformal_set(
    probs: dict[CauseKey, float], coverage: float, stub_threshold: float
) -> ConformalOut:
    real = _real_step()
    if real is None:
        return _stub(probs, coverage, stub_threshold)
    by_text = {key_text(k): k for k in probs}
    try:
        chosen = real({key_text(k): p for k, p in probs.items()})
    except Exception as exc:  # fail closed: an empty set means ask_human, never the stub
        log.exception("conformal_set failed; returning an empty set (ask_human)")
        return ConformalOut(
            (), coverage, stub=False, calibrated=False, error=f"{type(exc).__name__}: {exc}"[:200]
        )
    members = tuple(
        sorted((by_text[t] for t in chosen if t in by_text), key=lambda k: (-probs[k], k))
    )
    calibrated = bool(getattr(real, "calibrated_on_tier1", False))
    n, interval = _interval_for(real, coverage) if calibrated else (None, None)
    return ConformalOut(
        members,
        coverage,
        stub=False,
        calibrated=calibrated,
        n_calibration=n,
        coverage_interval=interval,
    )
