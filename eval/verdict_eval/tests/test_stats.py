import math

import numpy as np
import pytest
from verdict_eval.stats import (
    clustered_bootstrap,
    group_by_variant,
    paired_bootstrap,
    rule_of_three_upper,
)


def test_constant_data_has_zero_width_interval():
    est = clustered_bootstrap({"a": [1, 1], "b": [1, 1, 1]}, B=2000, seed=1)
    assert (est.mean, est.lo, est.hi) == (1.0, 1.0, 1.0)
    assert est.n_variants == 2 and est.n_runs == 5


def test_variant_means_weight_variants_equally():
    est = clustered_bootstrap({"a": [1, 1, 1, 1], "b": [0]}, B=500, seed=1)
    assert est.mean == 0.5  # not 0.8: repeats of a variant aren't independent samples


def test_bernoulli_interval_matches_normal_approximation():
    rng = np.random.default_rng(0)
    data = {f"v{i}": [float(rng.random() < 0.7)] for i in range(400)}
    est = clustered_bootstrap(data, B=10_000, seed=2)
    half = (est.hi - est.lo) / 2
    expected = 1.96 * math.sqrt(est.mean * (1 - est.mean) / 400)
    assert half == pytest.approx(expected, rel=0.15)
    assert est.lo < est.mean < est.hi  # coverage of the true p is tested by simulation below


def test_clustered_interval_wider_than_iid_when_repeats_correlated():
    rng = np.random.default_rng(3)
    data = {}
    for i in range(30):  # each variant is either always solved or never: repeats add nothing
        outcome = float(rng.random() < 0.5)
        data[f"v{i}"] = [outcome] * 5
    clustered = clustered_bootstrap(data, B=4000, seed=4)
    flat = clustered_bootstrap(
        {f"r{i}": [x] for i, x in enumerate(sum(data.values(), []))}, B=4000, seed=4
    )
    assert (clustered.hi - clustered.lo) > 1.8 * (flat.hi - flat.lo)


def test_coverage_simulation_is_near_nominal():
    rng = np.random.default_rng(5)
    true_p, hits, trials = 0.6, 0, 300
    for t in range(trials):
        variant_p = np.clip(rng.normal(true_p, 0.15, size=40), 0, 1)
        data = {f"v{i}": list((rng.random(3) < p).astype(float)) for i, p in enumerate(variant_p)}
        est = clustered_bootstrap(data, B=1000, seed=t)
        hits += est.lo <= true_p <= est.hi  # population mean of variant success rates
    assert 0.90 <= hits / trials <= 0.99


def test_paired_difference_of_identical_systems_centres_on_zero():
    a = {f"v{i}": [i % 2, (i + 1) % 2] for i in range(20)}
    est = paired_bootstrap(a, a, B=2000, seed=1)
    assert est.mean == 0 and est.lo == 0 and est.hi == 0


def test_paired_difference_uses_only_shared_variants_and_is_signed():
    a = {"x": [1, 1], "y": [1, 0], "only_a": [1]}
    b = {"x": [0, 0], "y": [0, 0], "only_b": [0]}
    est = paired_bootstrap(a, b, B=2000, seed=1)
    assert est.n_variants == 2
    assert est.mean == pytest.approx((1.0 + 0.5) / 2)
    assert est.lo >= 0.5 - 1e-9


def test_pairing_beats_unpaired_when_variants_differ_in_difficulty():
    rng = np.random.default_rng(9)
    difficulty = rng.random(25)
    a = {f"v{i}": list(d + rng.normal(0.1, 0.02, 3)) for i, d in enumerate(difficulty)}
    b = {f"v{i}": list(d + rng.normal(0.0, 0.02, 3)) for i, d in enumerate(difficulty)}
    paired = paired_bootstrap(a, b, B=3000, seed=2)
    ea, eb = clustered_bootstrap(a, B=3000, seed=2), clustered_bootstrap(b, B=3000, seed=3)
    assert paired.lo > 0  # the 0.1 improvement is detected
    assert (paired.hi - paired.lo) < 0.5 * ((ea.hi - ea.lo) + (eb.hi - eb.lo))


def test_none_values_are_dropped_and_empty_returns_none():
    assert clustered_bootstrap({"a": [None, None]}, B=10, seed=1) is None
    est = clustered_bootstrap({"a": [None, 2.0], "b": [4.0]}, B=10, seed=1)
    assert est.mean == 3.0 and est.n_runs == 2


def test_group_by_variant_and_rule_of_three():
    rows = [
        {"variant_id": "a", "m": True},
        {"variant_id": "a", "m": False},
        {"variant_id": "b", "m": None},
    ]
    assert group_by_variant(rows, "m") == {"a": [1.0, 0.0], "b": [None]}
    assert rule_of_three_upper(100) == pytest.approx(0.03)
