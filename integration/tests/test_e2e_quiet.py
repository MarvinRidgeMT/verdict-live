"""make e2e waits for the previous run's alerts to clear before it injects (Sid, machine C)."""

from types import SimpleNamespace

from integration import e2e


class _Prom:
    def __init__(self, answers):
        self.answers = list(answers)

    def vector(self, query, label="service_name"):
        assert query == 'ALERTS{namespace="boutique"}' and label == "alertname"
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _run(monkeypatch, answers, budget="0"):
    import verify.http as vh

    monkeypatch.setenv("VERDICT_E2E_QUIET_S", budget)
    monkeypatch.setattr(vh, "Prometheus", lambda: _Prom(answers))
    monkeypatch.setattr(e2e.time, "sleep", lambda s: None)
    return e2e._Pipeline._wait_quiet(SimpleNamespace())


def test_quiet_cluster_passes(monkeypatch):
    assert _run(monkeypatch, [{}]) is None


def test_waits_for_alerts_to_clear(monkeypatch):
    assert _run(monkeypatch, [{"DependencyErrorRate": 1.0}, {}], budget="60") is None


def test_alerts_that_never_clear_fail(monkeypatch):
    out = _run(monkeypatch, [{"DependencyErrorRate": 1.0, "PodNotReady": 1.0}])
    assert out and "DependencyErrorRate, PodNotReady" in out


def test_no_prometheus_is_not_a_failure(monkeypatch):
    import verify.http as vh

    class Down:
        def vector(self, *a, **k):
            raise vh.HttpError("refused")

    monkeypatch.setattr(vh, "Prometheus", Down)
    assert e2e._Pipeline._wait_quiet(SimpleNamespace()) is None
