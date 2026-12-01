from __future__ import annotations

import math
from collections import Counter

import pytest
from verdict_eval.history.config import FALLBACK_TIME_TO_ALERT_S, HEALTHY_FAMILY, JITTER_FRACTION
from verdict_eval.history.models import TimingEstimate, Variant
from verdict_eval.history.plan import (
    Plan,
    allocate_repeats,
    build_plan,
    compute_repeats,
    estimate_minutes_per_sample,
    healthy_count,
    imbalanced,
)
from verdict_eval.history.simulated import SimulatedPlatform


class TestComputeRepeats:
    def test_exact_division(self) -> None:
        # 8 h = 480 min; 20 variants x 4 min = 80 min per round -> 6 rounds
        assert compute_repeats(8, 20, 4) == 6

    def test_floors_partial_rounds(self) -> None:
        assert compute_repeats(8, 20, 4.5) == 5  # 480 / 90 = 5.33

    def test_minimum_two_when_budget_is_tight(self) -> None:
        assert compute_repeats(0.5, 40, 5) == 2

    def test_minimum_two_at_the_boundary(self) -> None:
        assert compute_repeats(8, 48, 5) == 2  # exactly 2
        assert compute_repeats(8, 49, 5) == 2  # 1.96 -> floored to 1, raised to 2

    def test_single_variant(self) -> None:
        assert compute_repeats(1, 1, 3) == 20

    @pytest.mark.parametrize("n_variants", [0, -1])
    def test_rejects_no_variants(self, n_variants: int) -> None:
        with pytest.raises(ValueError, match="no train variants"):
            compute_repeats(8, n_variants, 4)

    @pytest.mark.parametrize("budget", [0, -1, math.nan, math.inf])
    def test_rejects_bad_budget(self, budget: float) -> None:
        with pytest.raises(ValueError, match="budget"):
            compute_repeats(budget, 10, 4)

    @pytest.mark.parametrize("minutes", [0, -2, math.nan])
    def test_rejects_bad_minutes(self, minutes: float) -> None:
        with pytest.raises(ValueError, match="minutes"):
            compute_repeats(8, 10, minutes)


class TestHealthyCount:
    def test_about_fifteen_percent_of_total(self) -> None:
        n_fault = 100
        n_healthy = healthy_count(n_fault)
        assert n_healthy == 18
        assert n_healthy / (n_fault + n_healthy) == pytest.approx(0.15, abs=0.01)

    def test_zero_fault_samples(self) -> None:
        assert healthy_count(0) == 0

    def test_rejects_bad_fraction(self) -> None:
        with pytest.raises(ValueError):
            healthy_count(10, 1.0)


def _variant(vid: str, tta: float | None, onset: float = 0.0, family: str = "oom") -> Variant:
    return Variant(
        vid, family, "train", f"{family}:x", "chaos", onset_delay_s=onset, time_to_alert_s=tta
    )


class TestMinutesPerSample:
    def test_mean_of_reset_onset_alert_evidence_clear(self) -> None:
        timing = TimingEstimate(reset_s=60, clear_s=40)
        vs = [_variant("a", 120, onset=20), _variant("b", 240, onset=20)]
        # (60 + 20 + 120 + 20 + 40) = 260 s and 380 s -> mean 320 s
        assert estimate_minutes_per_sample(vs, timing) == pytest.approx(320 / 60)

    def test_falls_back_when_time_to_alert_unknown(self) -> None:
        timing = TimingEstimate(reset_s=0, clear_s=0)
        got = estimate_minutes_per_sample([_variant("a", None)], timing)
        assert got == pytest.approx((FALLBACK_TIME_TO_ALERT_S + 20) / 60)

    def test_rejects_empty(self) -> None:
        with pytest.raises(ValueError):
            estimate_minutes_per_sample([], TimingEstimate(1, 1))


class TestBuildPlan:
    def test_counts_match_k_and_healthy_share(self, make_plan) -> None:
        plan = make_plan(SimulatedPlatform(), budget_h=8)
        per_variant = Counter(s.variant_id for s in plan.specs if s.kind == "fault")
        assert set(per_variant.values()) == {plan.repeats}
        assert plan.n_fault_samples == plan.repeats * plan.n_variants
        assert sum(1 for s in plan.specs if s.kind == "healthy") == plan.n_healthy
        assert plan.n_healthy / plan.total == pytest.approx(0.15, abs=0.02)

    def test_same_seed_same_order(self, make_plan) -> None:
        a = make_plan(SimulatedPlatform(), seed=42)
        b = make_plan(SimulatedPlatform(), seed=42)
        assert [(s.variant_id, s.onset_delay_s, s.users_factor) for s in a.specs] == [
            (s.variant_id, s.onset_delay_s, s.users_factor) for s in b.specs
        ]

    def test_different_seed_different_order(self, make_plan) -> None:
        a = make_plan(SimulatedPlatform(), seed=1)
        b = make_plan(SimulatedPlatform(), seed=2)
        assert [s.variant_id for s in a.specs] != [s.variant_id for s in b.specs]

    def test_order_is_not_in_blocks(self, make_plan) -> None:
        plan = make_plan(SimulatedPlatform(), budget_h=8)
        ids = [s.variant_id for s in plan.specs]
        same_as_next = sum(1 for x, y in zip(ids, ids[1:], strict=False) if x == y)
        assert same_as_next < len(ids) * 0.3  # blocks would make this close to len(ids)

    def test_jitter_within_thirty_percent(self, make_plan) -> None:
        sim = SimulatedPlatform()
        base = {v.variant_id: v.onset_delay_s for v in sim.catalog}
        plan = make_plan(sim, budget_h=8)
        for s in plan.specs:
            assert 1 - JITTER_FRACTION <= s.users_factor <= 1 + JITTER_FRACTION
            if s.kind == "fault":
                ratio = s.onset_delay_s / base[s.variant_id]
                assert 1 - JITTER_FRACTION - 0.01 <= ratio <= 1 + JITTER_FRACTION + 0.01
        assert len({s.users_factor for s in plan.specs}) > len(plan.specs) // 2  # repeats differ

    def test_ids_unique_and_opaque(self, make_plan) -> None:
        plan = make_plan(SimulatedPlatform(), budget_h=8)
        ids = [s.sample_id for s in plan.specs]
        assert len(set(ids)) == len(ids)
        for s in plan.specs:
            assert s.variant_id is None or s.variant_id not in s.sample_id
            assert s.family not in s.sample_id

    def test_duplicate_ids_rejected(self) -> None:
        sim = SimulatedPlatform()
        with pytest.raises(ValueError, match="duplicate"):
            build_plan(sim.catalog, sim.timing_estimate(), 1, 1, lambda p: f"{p}_same", "hist")

    def test_json_round_trip(self, make_plan) -> None:
        plan = make_plan(SimulatedPlatform())
        assert Plan.from_json(plan.to_json()) == plan

    def test_rejects_unknown_format(self, make_plan) -> None:
        raw = make_plan(SimulatedPlatform()).to_json() | {"format_version": 99}
        with pytest.raises(ValueError, match="format"):
            Plan.from_json(raw)

    def test_over_budget_flag(self) -> None:
        sim = SimulatedPlatform()
        tight = build_plan(sim.catalog, sim.timing_estimate(), 0.25, 1, sim.new_id, "hist")
        assert tight.repeats == 2 and tight.over_budget


class TestImbalanced:
    def test_balanced_within_twenty_percent(self) -> None:
        assert imbalanced({"a": 10, "b": 11, "c": 12, HEALTHY_FAMILY: 3}) == {}

    def test_flags_outliers_and_ignores_healthy(self) -> None:
        got = imbalanced({"a": 10, "b": 10, "c": 20, HEALTHY_FAMILY: 1})
        assert "c" in got and HEALTHY_FAMILY not in got

    def test_pairwise_not_distance_from_mean(self) -> None:
        # 8 and 12 are each within 20% of the mean 10, but 12 is 50% more than 8.
        assert imbalanced({"a": 8, "b": 12}) == {"a": 8, "b": 12}

    def test_empty(self) -> None:
        assert imbalanced({}) == {}


def _catalog(spec: dict[str, int]) -> list[Variant]:
    return [
        Variant(f"{fam}-{i}", fam, "train", f"{fam}:x", "chaos", time_to_alert_s=120)
        for fam, n in spec.items()
        for i in range(n)
    ]


class TestAllocateRepeats:
    def test_even_catalog_gets_k_each(self) -> None:
        reps = allocate_repeats(_catalog({"a": 2, "b": 2}), 5)
        assert set(reps.values()) == {5}

    def test_uneven_catalog_is_balanced_per_family(self) -> None:
        variants = _catalog({"oom": 3, "crash": 2, "lat": 2, "noise": 2})
        reps = allocate_repeats(variants, 6)
        per_family = Counter()
        for v in variants:
            per_family[v.family] += reps[v.variant_id]
        assert imbalanced(per_family) == {}
        assert sum(reps.values()) == pytest.approx(6 * len(variants), abs=len(per_family))

    def test_every_variant_gets_at_least_two(self) -> None:
        reps = allocate_repeats(_catalog({"big": 10, "small": 1}), 2)
        assert min(reps.values()) >= 2

    def test_uneven_plan_passes_balance(self) -> None:
        sim = SimulatedPlatform(catalog=_catalog({"oom": 3, "crash": 2, "lat": 2}))
        plan = build_plan(sim.catalog, sim.timing_estimate(), 8, 1, sim.new_id, "hist")
        assert plan.imbalanced_families() == {}


class TestQuietWindows:
    def test_only_quiet_samples_have_a_window(self, make_plan) -> None:
        sim = SimulatedPlatform()
        quiet = {v.variant_id for v in sim.catalog if not v.expects_alert}
        for s in make_plan(sim, budget_h=8).specs:
            expect_window = s.kind == "healthy" or s.variant_id in quiet
            assert (s.window_s is not None) == expect_window

    def test_healthy_and_benign_window_lengths_overlap(self, make_plan) -> None:
        plan = make_plan(SimulatedPlatform(), budget_h=8)
        healthy = [s.window_s for s in plan.specs if s.kind == "healthy"]
        benign = [s.window_s for s in plan.specs if s.family == "benign_noise"]
        assert len(set(healthy)) > 1  # not a constant
        assert min(benign) < max(healthy) and min(healthy) < max(benign)
