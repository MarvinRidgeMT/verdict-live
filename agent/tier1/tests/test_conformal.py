import math
import sys
import types

import pytest

from agent.tier1.conformal import _binom_tail, conformal_set, coverage_interval

A = ("networkpolicy_blocks_dependency", "NetworkPolicy/boutique/c")
B = ("wrong_env_value", "Deployment/boutique/a")
C = ("injected_latency", "Deployment/boutique/b")
D = ("cpu_limit_too_low", "Deployment/boutique/d")


def test_stub_threshold_and_cap(monkeypatch):
    # the stub path, whether or not a frozen conformal.json ships
    monkeypatch.setattr("agent.tier1.conformal._real_step", lambda: None)
    out = conformal_set({A: 0.5, B: 0.31, C: 0.30, D: 0.4}, 0.9, 0.30)
    assert out.stub is True and out.calibrated is False
    assert out.members == (A, D, B)  # by probability, at most 3


def test_stub_can_be_empty():
    assert conformal_set({A: 0.1}, 0.9, 0.30).members == ()


def test_real_conformal_step_is_used_when_present(monkeypatch):
    fake = types.ModuleType("agent.evidence")

    def real(scores):
        assert set(scores) == {
            "networkpolicy_blocks_dependency@NetworkPolicy/boutique/c",
            "wrong_env_value@Deployment/boutique/a",
        }
        return {"wrong_env_value@Deployment/boutique/a"}

    fake.conformal_set = real
    monkeypatch.setitem(sys.modules, "agent.evidence", fake)
    out = conformal_set({A: 0.9, B: 0.1}, 0.9, 0.30)
    assert out.members == (B,) and out.stub is False


def test_broken_real_step_fails_closed(monkeypatch):
    """Codex #6: a failing calibrated step must not silently become an actionable stub."""
    fake = types.ModuleType("agent.evidence")

    def real(scores):
        raise RuntimeError("model not loaded")

    fake.conformal_set = real
    monkeypatch.setitem(sys.modules, "agent.evidence", fake)
    out = conformal_set({A: 0.9}, 0.9, 0.30)
    assert out.members == () and out.stub is False and out.error


def test_agent_evidence_has_no_conformal_set_without_a_tier1_calibration():
    """Until evidence/calibration/conformal.json holds a frozen Tier 1 calibration, the agent
    keeps its labelled stub (no `conformal_set` on agent.evidence)."""
    import importlib

    from evidence import conformal as ev_conformal

    module = importlib.import_module("agent.evidence")
    if ev_conformal.agent_hook() is None:
        assert not hasattr(module, "conformal_set")
    else:
        assert module.conformal_set.calibrated_on_tier1 is True


# --- coverage interval (Angelopoulos & Bates 2021, arXiv 2107.07511: Beta(k, n+1-k)) ----------


def test_coverage_interval_n30_alpha10_matches_the_paper_example():
    low, high = coverage_interval(30, 0.10)
    assert low == pytest.approx(0.8047, abs=5e-4)  # Beta(28, 3) 5th percentile
    assert high == pytest.approx(0.9722, abs=5e-4)  # and 95th
    assert low < 0.90 < high


def test_coverage_interval_brackets_the_beta_mean_and_narrows_with_n():
    # the frozen calibration (alpha 0.25, n 38): k = 30, Beta(30, 9), mean 30/39
    low, high = coverage_interval(38, 0.25)
    assert low == pytest.approx(0.6521, abs=5e-4) and high == pytest.approx(0.8705, abs=5e-4)
    assert low < 30 / 39 < high
    wide, narrow = coverage_interval(30, 0.1), coverage_interval(3000, 0.1)
    assert narrow[1] - narrow[0] < wide[1] - wide[0]
    assert narrow[0] < 0.90 < narrow[1]


def test_coverage_interval_is_the_beta_quantile():
    n, alpha = 30, 0.10
    k = math.ceil((n + 1) * (1 - alpha))
    low, high = coverage_interval(n, alpha)
    assert _binom_tail(n, k, low) == pytest.approx(0.05, abs=1e-9)
    assert _binom_tail(n, k, high) == pytest.approx(0.95, abs=1e-9)
    lo2, hi2 = coverage_interval(n, alpha, lo=0.25, hi=0.75)
    assert low < lo2 < hi2 < high


@pytest.mark.parametrize(
    "n, alpha",
    [(0, 0.1), (-3, 0.1), (5, 0.1), (8, 0.1), (30, 0.0), (30, 1.0), (30, -0.2)],
)
def test_no_interval_without_a_finite_calibration(n, alpha):
    # n=5/8 at alpha 0.1: k > n, q_hat is infinite and every set is "everything"
    assert coverage_interval(n, alpha) is None


def test_bad_quantiles_give_no_interval():
    assert coverage_interval(30, 0.1, lo=0.95, hi=0.05) is None
    assert coverage_interval(30, 0.1, lo=0.0, hi=0.95) is None


def _fake_real(monkeypatch, *, n=30, alpha=0.10, tier1=True):
    fake = types.ModuleType("agent.evidence")

    def real(scores):
        return {"wrong_env_value@Deployment/boutique/a"}

    real.calibrated_on_tier1 = tier1
    real.calibration = types.SimpleNamespace(n=n, alpha=alpha)
    fake.conformal_set = real
    monkeypatch.setitem(sys.modules, "agent.evidence", fake)


def test_calibrated_step_carries_n_and_interval(monkeypatch):
    _fake_real(monkeypatch)
    out = conformal_set({A: 0.1, B: 0.9}, 0.90, 0.30)
    assert out.calibrated is True and out.n_calibration == 30
    low, high = out.coverage_interval
    assert low == pytest.approx(0.8047, abs=5e-4) and high == pytest.approx(0.9722, abs=5e-4)


def test_stub_and_uncalibrated_steps_carry_no_interval(monkeypatch):
    monkeypatch.setattr("agent.tier1.conformal._real_step", lambda: None)
    stub = conformal_set({A: 0.9}, 0.9, 0.30)
    assert stub.coverage_interval is None and stub.n_calibration is None
    monkeypatch.undo()
    _fake_real(monkeypatch, tier1=False)
    out = conformal_set({B: 0.9}, 0.9, 0.30)
    assert out.calibrated is False and out.coverage_interval is None and out.n_calibration is None


def test_level_mismatch_gives_no_interval(monkeypatch):
    # the reported target must be the one the calibration was fit for, or the range lies
    _fake_real(monkeypatch, alpha=0.25)
    out = conformal_set({B: 0.9}, 0.90, 0.30)
    assert out.calibrated is True and out.coverage_interval is None


def test_calibration_without_n_gives_no_interval(monkeypatch):
    _fake_real(monkeypatch)
    sys.modules["agent.evidence"].conformal_set.calibration = None
    out = conformal_set({B: 0.9}, 0.90, 0.30)
    assert out.coverage_interval is None and out.n_calibration is None
