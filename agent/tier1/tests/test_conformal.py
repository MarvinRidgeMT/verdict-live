import sys
import types

from agent.tier1.conformal import conformal_set

A = ("networkpolicy_blocks_dependency", "NetworkPolicy/boutique/c")
B = ("wrong_env_value", "Deployment/boutique/a")
C = ("injected_latency", "Deployment/boutique/b")
D = ("cpu_limit_too_low", "Deployment/boutique/d")


def test_stub_threshold_and_cap():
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
