import json

import numpy as np

from evidence import cause_scores, decide
from evidence.features import FEATURES, TargetSignals


def _sig(svc, **vals):
    s = TargetSignals(svc)
    s.values.update(vals)
    return s


def test_prior_points_at_obvious_causes():
    sig = {
        "cartservice": _sig("cartservice", oom=1, restarts=0.6, alerting=1),
        "frontend": _sig("frontend", error_lines=0.3, upstream_errors=1),
    }
    scores = cause_scores.score_targets(sig, cause_scores.CauseModel.prior())
    top = max(scores, key=scores.get)
    assert top == "memory_limit_too_low@Deployment/boutique/cartservice" and scores[top] > 0.8
    sig = {"adservice": _sig("adservice", image_pull=1)}
    scores = cause_scores.score_targets(sig, cause_scores.CauseModel.prior())
    assert max(scores, key=scores.get).startswith("bad_image_tag@")


def test_fit_learns_a_signal_the_prior_lacks():
    cls = cause_scores.classes()
    rng = np.random.default_rng(0)
    i_roll, f = cls.index("rollout_strategy_blocks"), FEATURES.index("sie_error_lines")
    x = rng.random((200, len(FEATURES))) * 0.1
    y = [cls.index(cause_scores.NONE)] * 200
    x[:100, f] = 1.0
    y[:100] = [i_roll] * 100
    m = cause_scores.fit(x, y, steps=800)
    probe = np.zeros((1, len(FEATURES)))
    probe[0, f] = 1.0
    assert m.proba(probe)[0].argmax() == i_roll


def test_stale_model_file_falls_back_to_prior(tmp_path):
    path = tmp_path / "m.json"
    m = cause_scores.CauseModel.prior()
    m.save(path)
    assert cause_scores.CauseModel.load(path).source == "fitted"
    doc = json.loads(path.read_text())
    doc["features"] = doc["features"][:-1]
    path.write_text(json.dumps(doc))
    assert cause_scores.CauseModel.load(path).source == "prior"


K = "memory_limit_too_low@Deployment/boutique/cartservice"


def test_rule_decision():
    assert decide.rule_decision({K: 0.95, "x@Deployment/boutique/f": 0.1})[0] == "act"
    assert decide.rule_decision({K: 0.7})[0] == "escalate"
    assert decide.rule_decision({K: 0.9, "x@D/b/f": 0.75})[0] == "escalate"
    assert decide.rule_decision({"injected_latency@Deployment/boutique/c": 0.99})[0] == "escalate"
    assert decide.rule_decision({})[0] == "escalate"


def test_sie_can_veto_but_never_upgrade(fake_sie):
    fake_sie.noul = 0.9  # "yes" to every question: q_multiple/q_noise veto
    d = decide.decide({K: 0.95}, "state", use_sie=True)
    assert d["label"] == "escalate" and d["source"] == "rules+sie"
    fake_sie.noul = 0.5  # (new state text each time: answers are cached per state)
    assert decide.decide({K: 0.95}, "state 2", use_sie=True)["label"] == "act"
    fake_sie.noul = 0.0
    assert decide.decide({K: 0.5}, "state 3", use_sie=True)["label"] == "escalate"


def test_decide_model_down_keeps_rules(fake_sie):
    fake_sie.fail.add("system_one")
    d = decide.decide({K: 0.95}, "state", use_sie=True)
    assert d["label"] == "act" and d["source"] == "rules"


def test_dependency_question_is_not_asked_and_cannot_veto(monkeypatch):
    # Live probes: q_dependency scored 0.34-0.48 on every state and two rewordings vetoed a
    # noise-only state instead (docs/evidence/live-check.md), so it was taken out.
    assert "q_dependency" not in decide.questions()
    answers = {"q_single_known": 0.9, "q_multiple": 0.1, "q_noise": 0.1, "q_dependency": 0.99}
    monkeypatch.setattr(decide, "ask", lambda state: answers)
    d = decide.decide({K: 0.95}, "state", use_sie=True)
    assert d["label"] == "act" and not any("q_dependency" in w for w in d["why"])
