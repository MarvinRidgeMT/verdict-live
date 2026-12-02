"""Budget math and the seeded, shuffled sample schedule."""

from __future__ import annotations

import math
import random
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .config import (
    BALANCE_TOLERANCE,
    EVIDENCE_COLLECTION_S,
    FALLBACK_TIME_TO_ALERT_S,
    HEALTHY_FAMILY,
    HEALTHY_FRACTION,
    JITTER_FRACTION,
    LOCK_RELEASE_GAP_S,
    MIN_REPEATS,
)
from .models import SampleSpec, TimingEstimate, Variant

PLAN_FORMAT_VERSION = 1


def compute_repeats(budget_h: float, n_variants: int, minutes_per_sample: float) -> int:
    """K = floor(budget / (n_variants x minutes_per_sample)), at least MIN_REPEATS."""
    if n_variants <= 0:
        raise ValueError("no train variants to sample")
    if not math.isfinite(budget_h) or budget_h <= 0:
        raise ValueError(f"budget must be a positive number of hours, got {budget_h}")
    if not math.isfinite(minutes_per_sample) or minutes_per_sample <= 0:
        raise ValueError(f"minutes per sample must be positive, got {minutes_per_sample}")
    k = math.floor(budget_h * 60 / (n_variants * minutes_per_sample))
    return max(MIN_REPEATS, k)


def healthy_count(n_fault_samples: int, fraction: float = HEALTHY_FRACTION) -> int:
    """Healthy samples so they make up about `fraction` of the total."""
    if n_fault_samples <= 0:
        return 0
    if not 0 <= fraction < 1:
        raise ValueError("healthy fraction must be in [0, 1)")
    return round(n_fault_samples * fraction / (1 - fraction))


def observation_window_s(variant: Variant) -> float:
    return (
        variant.time_to_alert_s if variant.time_to_alert_s is not None else FALLBACK_TIME_TO_ALERT_S
    )


def healthy_window_s(variants: Sequence[Variant]) -> float:
    """Healthy windows last as long as a typical fault window, so length gives nothing away."""
    return (
        statistics.median(observation_window_s(v) for v in variants)
        if variants
        else FALLBACK_TIME_TO_ALERT_S
    )


def estimate_minutes_per_sample(variants: Sequence[Variant], timing: TimingEstimate) -> float:
    """Mean over variants of reset + onset + time-to-alert + evidence + clear."""
    if not variants:
        raise ValueError("no train variants to sample")
    per_variant = [
        timing.reset_s
        + v.onset_delay_s
        + observation_window_s(v)
        + EVIDENCE_COLLECTION_S
        + timing.clear_s
        for v in variants
    ]
    return statistics.fmean(per_variant) / 60


def _jitter(rng: random.Random) -> float:
    return round(1 + rng.uniform(-JITTER_FRACTION, JITTER_FRACTION), 3)


@dataclass(frozen=True)
class Plan:
    seed: int
    budget_h: float
    repeats: int
    minutes_per_sample: float
    n_variants: int
    n_fault_samples: int
    n_healthy: int
    healthy_window_s: float
    specs: tuple[SampleSpec, ...]

    @property
    def total(self) -> int:
        return len(self.specs)

    @property
    def eta_minutes(self) -> float:
        return self.total * (self.minutes_per_sample + LOCK_RELEASE_GAP_S / 60)

    @property
    def over_budget(self) -> bool:
        return self.eta_minutes > self.budget_h * 60

    def family_counts(self) -> Counter[str]:
        return Counter(s.family for s in self.specs)

    def imbalanced_families(self) -> dict[str, int]:
        return imbalanced(self.family_counts())

    def to_json(self) -> dict[str, Any]:
        return {
            "format_version": PLAN_FORMAT_VERSION,
            "seed": self.seed,
            "budget_h": self.budget_h,
            "repeats": self.repeats,
            "minutes_per_sample": self.minutes_per_sample,
            "n_variants": self.n_variants,
            "n_fault_samples": self.n_fault_samples,
            "n_healthy": self.n_healthy,
            "healthy_window_s": self.healthy_window_s,
            "total": self.total,
            "eta_minutes": round(self.eta_minutes, 1),
            "specs": [s.to_json() for s in self.specs],
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Plan:
        if raw.get("format_version") != PLAN_FORMAT_VERSION:
            raise ValueError(f"unsupported plan format {raw.get('format_version')!r}")
        return cls(
            seed=int(raw["seed"]),
            budget_h=float(raw["budget_h"]),
            repeats=int(raw["repeats"]),
            minutes_per_sample=float(raw["minutes_per_sample"]),
            n_variants=int(raw["n_variants"]),
            n_fault_samples=int(raw["n_fault_samples"]),
            n_healthy=int(raw["n_healthy"]),
            healthy_window_s=float(raw["healthy_window_s"]),
            specs=tuple(SampleSpec.from_json(s) for s in raw["specs"]),
        )


def imbalanced(counts: Mapping[str, int], tolerance: float = BALANCE_TOLERANCE) -> dict[str, int]:
    """Fault-family counts when they are not within +/-20% of each other
    (largest > 1.2 x smallest); empty when balanced. Healthy is excluded."""
    fault = {f: n for f, n in counts.items() if f != HEALTHY_FAMILY}
    if len(fault) < 2:
        return {}
    if max(fault.values()) <= (1 + tolerance) * min(fault.values()):
        return {}
    return dict(sorted(fault.items()))


def allocate_repeats(variants: Sequence[Variant], k: int) -> dict[str, int]:
    """Repeats per variant so every family gets about the same number of samples.

    The spec's K applies per variant, which makes family counts proportional to
    variants per family and breaks its own +/-20% balance rule. So the K budget
    (K x n_variants samples) is split evenly across families, then across each
    family's variants, with every variant still getting at least MIN_REPEATS.
    """
    by_family: dict[str, list[Variant]] = defaultdict(list)
    for v in sorted(variants, key=lambda v: v.variant_id):
        by_family[v.family].append(v)
    per_family = k * len(variants) / len(by_family)
    repeats: dict[str, int] = {}
    for members in by_family.values():
        target = max(MIN_REPEATS * len(members), round(per_family))
        base, extra = divmod(target, len(members))
        for i, v in enumerate(members):
            repeats[v.variant_id] = base + (1 if i < extra else 0)
    return repeats


def _quiet_window_s(rng: random.Random, windows: Sequence[float]) -> float:
    """A window length for a sample that is not expected to alert: a random variant's
    observation window, jittered. Healthy and quiet benign-noise samples share it."""
    return round(rng.choice(windows) * _jitter(rng), 1)


def build_plan(
    variants: Sequence[Variant],
    timing: TimingEstimate,
    budget_h: float,
    seed: int,
    new_id: Callable[[str], str],
    id_prefix: str,
) -> Plan:
    minutes = estimate_minutes_per_sample(variants, timing)
    k = compute_repeats(budget_h, len(variants), minutes)
    repeats = allocate_repeats(variants, k)
    rng = random.Random(seed)
    windows = sorted(observation_window_s(v) for v in variants)

    drafts: list[dict[str, Any]] = [
        {
            "kind": "fault",
            "variant_id": v.variant_id,
            "family": v.family,
            "repeat": r,
            "base": v.onset_delay_s,
            "quiet": not v.expects_alert,
        }
        for v in sorted(variants, key=lambda v: v.variant_id)
        for r in range(repeats[v.variant_id])
    ]
    n_fault = len(drafts)
    n_healthy = healthy_count(n_fault)
    drafts += [
        {
            "kind": "healthy",
            "variant_id": None,
            "family": HEALTHY_FAMILY,
            "repeat": r,
            "base": 0.0,
            "quiet": True,
        }
        for r in range(n_healthy)
    ]
    rng.shuffle(drafts)

    specs = tuple(
        SampleSpec(
            sample_id=new_id(id_prefix),
            kind=d["kind"],
            variant_id=d["variant_id"],
            family=d["family"],
            repeat=d["repeat"],
            onset_delay_s=round(d["base"] * _jitter(rng), 1),
            users_factor=_jitter(rng),
            window_s=_quiet_window_s(rng, windows) if d["quiet"] else None,
        )
        for d in drafts
    )
    if len({s.sample_id for s in specs}) != len(specs):
        raise ValueError("new_id returned duplicate sample ids")

    return Plan(
        seed=seed,
        budget_h=budget_h,
        repeats=k,
        minutes_per_sample=minutes,
        n_variants=len(variants),
        n_fault_samples=n_fault,
        n_healthy=n_healthy,
        healthy_window_s=healthy_window_s(variants),
        specs=specs,
    )


def describe(plan: Plan) -> str:
    lines = [
        f"Plan (seed {plan.seed}, budget {plan.budget_h:g} h)",
        f"  {plan.n_variants} train variants, K={plan.repeats} "
        f"-> {plan.n_fault_samples} fault samples (spread evenly across families)",
        f"  + {plan.n_healthy} healthy samples ({plan.n_healthy / max(plan.total, 1):.0%})",
        f"  = {plan.total} samples, ~{plan.minutes_per_sample:.1f} min each",
        f"  ETA {plan.eta_minutes / 60:.1f} h",
        "  per family: " + ", ".join(f"{f}={n}" for f, n in sorted(plan.family_counts().items())),
    ]
    if plan.over_budget:
        lines.append(
            f"  WARNING: ETA exceeds the {plan.budget_h:g} h budget "
            "(K is floored at 2, and healthy samples are on top of the K formula)."
        )
    if plan.imbalanced_families():
        lines.append(
            "  WARNING: family counts differ by more than 20% (a family has too many variants "
            f"for the 2-repeat minimum): {plan.imbalanced_families()}"
        )
    return "\n".join(lines)
