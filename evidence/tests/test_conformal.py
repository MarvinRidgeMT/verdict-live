import math

import numpy as np
import pytest

from evidence import conformal

KEYS = [f"c{i}@Deployment/boutique/s{i}" for i in range(6)]


def _draw(rng, n, two=False):
    """Calibrated synthetic model: the truth is sampled from the model's own probabilities."""
    out = []
    for _ in range(n):
        p = rng.dirichlet(np.full(len(KEYS), 0.4))
        truth = set(rng.choice(len(KEYS), size=2 if two else 1, replace=False, p=p))
        out.append(
            conformal.Example(
                dict(zip(KEYS, p.tolist(), strict=True)), frozenset(KEYS[i] for i in truth)
            )
        )
    return out


@pytest.mark.parametrize("method", conformal.METHODS)
def test_marginal_coverage_holds(method):
    covs = []
    for seed in range(40):
        rng = np.random.default_rng(seed)
        cal = conformal.fit(_draw(rng, 300), alpha=0.1, method=method, max_set=len(KEYS))
        test = _draw(rng, 500)
        covs.append(np.mean([conformal.covered(e.scores, e.truth, cal) for e in test]))
    # E[coverage] = ceil(301*0.9)/301 = 0.9003; 40 seeds x 500 keep the mean within ~0.01
    assert np.mean(covs) >= 0.88


def test_two_faults_need_both_covered():
    rng = np.random.default_rng(1)
    cal = conformal.fit(_draw(rng, 300, two=True), alpha=0.1, max_set=len(KEYS))
    test = _draw(rng, 400, two=True)
    assert np.mean([conformal.covered(e.scores, e.truth, cal) for e in test]) >= 0.86


def test_quantile_and_small_n():
    assert conformal.quantile([0.1, 0.2, 0.3, 0.4], 0.5) == 0.3  # ceil(5*0.5)=3rd
    assert math.isinf(conformal.quantile([0.1, 0.2], 0.1))
    cal = conformal.fit([conformal.Example({"a": 0.9}, frozenset({"a"}))], alpha=0.1)
    assert conformal.predict({"a": 0.9}, cal).status == "too_big"


def test_big_or_empty_sets_mean_unknown():
    cal = conformal.Calibration("lac", 0.1, 0.95, 50, "evidence", "t")
    r = conformal.predict({k: 0.2 for k in KEYS}, cal)
    assert r.status == "too_big" and r.members == ()
    cal = conformal.Calibration("lac", 0.1, 0.05, 50, "evidence", "t")
    assert conformal.predict({"a": 0.5, "b": 0.5}, cal).status == "empty"
    assert conformal.predict({"a": 0.97, "b": 0.03}, cal).members == ("a",)


def test_save_load_freeze_and_hook(tmp_path):
    path = tmp_path / "conformal.json"
    assert conformal.agent_hook(path) is None
    ex = [conformal.Example({"a": 0.9, "b": 0.1}, frozenset({"a"}))] * 40
    cal = conformal.fit(ex, alpha=0.1, score_source="tier1")
    digest = conformal.save(cal, path)
    assert len(digest) == 64 and conformal.load(path) == cal
    hook = conformal.agent_hook(path)
    assert hook({"a": 0.95, "b": 0.05}) == {"a"} and hook.calibrated_on_tier1 is True
    path.write_text(path.read_text().replace('"alpha": 0.1', '"alpha": 0.5'))
    with pytest.raises(conformal.CalibrationMissing):
        conformal.load(path)
    assert conformal.agent_hook(path) is None


def test_missing_truth_counts_as_uncovered():
    assert conformal.nonconformity({"a": 0.9}, ["zzz"], "lac") == 1.0
    assert conformal.nonconformity({"a": 0.9}, ["zzz"], "aps") == 1.0
    with pytest.raises(ValueError):
        conformal.nonconformity({"a": 1.0}, [], "lac")


def test_hook_ignores_a_calibration_on_evidence_scores(tmp_path):
    path = tmp_path / "conformal.json"
    ex = [conformal.Example({"a": 0.9, "b": 0.1}, frozenset({"a"}))] * 40
    conformal.save(conformal.fit(ex, alpha=0.1, score_source="evidence"), path)
    assert conformal.load(path).calibrated_on_tier1 is False
    assert conformal.agent_hook(path) is None  # wrong score source: the agent keeps its stub
