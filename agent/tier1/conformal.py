"""Hand cause probabilities to Abhinav's conformal step, or use a labelled stub until it lands.

Interface we call (agreed shape, see docs/agent/tier1.md):
    agent.evidence.conformal_set(scores: dict[str, float]) -> set[str]
where keys are "<cause_label>@<Kind/namespace/name>" and values are Tier 1 inclusion
probabilities. Until Abhinav calibrates on Tier 1 probabilities from train runs, the coverage
level is a target, not a guarantee: `calibrated` stays False.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

CauseKey = tuple[str, str]  # (cause_label, target "Kind/namespace/name")
MAX_STUB_MEMBERS = 3


@dataclass(frozen=True)
class ConformalOut:
    members: tuple[CauseKey, ...]
    coverage_level: float
    stub: bool
    calibrated: bool
    error: str = ""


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
    return ConformalOut(members, coverage, stub=False, calibrated=calibrated)
