"""Exact cause search on small synthetic graphs (plan Task 3, review rules R4-R7, R9)."""

import pytest

from agent.tier1.cause_search import (
    DecideScore,
    build_candidates,
    decide,
    inclusion_probs,
    search,
)
from agent.tier1.conformal import conformal_set
from agent.tier1.depgraph import DepGraph
from agent.tier1.evidence_facts import EvidenceFact
from agent.tier1.model import Hypothesis
from agent.tier1.observe import CheckResult
from agent.tier1.settings import Tier1Settings

# a -> b -> c, d -> c, x and y isolated
GRAPH = DepGraph(
    edges={
        "a": frozenset({"b"}),
        "b": frozenset({"c"}),
        "c": frozenset(),
        "d": frozenset({"c"}),
        "x": frozenset(),
        "y": frozenset(),
    },
    configmap_owner={},
)
S = Tier1Settings()
T, F, U = (CheckResult(v, "") for v in ("true", "false", "unknown"))
AFTER = "2026-12-02T14:05:00Z"
NO_TRAFFIC = {"kind": "no_traffic", "from": "a", "to": "c", "after": AFTER}
LOGS = {"kind": "log_pattern", "service": "c", "template_id": "t1"}


def ev(n: int) -> str:
    return f"ev-{n:012x}"


def facts(*services):
    return [EvidenceFact(ev(i + 1), f"fact {i + 1}", s) for i, s in enumerate(services)]


def err_rate(svc):
    return {"kind": "error_rate_above", "service": svc, "value": 0.05, "after": AFTER}


def hyp(label, target, sup=(), con=(), obs=()):
    return Hypothesis.model_validate(
        {
            "cause_label": label,
            "target_resource": target,
            "supporting_evidence_ids": [ev(i) for i in sup],
            "contradicting_evidence_ids": [ev(i) for i in con],
            "predicted_observations": list(obs),
        }
    )


SYMPTOM = "Deployment/boutique/a"
UPSTREAM = "NetworkPolicy/boutique/c"


def run(hyps, checks, fs, alerting, decide_scores=(), settings=S):
    cands, notes = build_candidates(
        hyps, checks, list(decide_scores), fs, GRAPH, frozenset(alerting), settings
    )
    result = search(cands, frozenset(alerting), len(fs), GRAPH, settings)
    probs = inclusion_probs(result.ranked, settings.temperature)
    conf = conformal_set(probs, settings.coverage, settings.stub_threshold)
    return cands, notes, result, decide(result, probs, conf)


def keys(members):
    return {(c.cause_label, c.target) for c in members}


def test_upstream_beats_symptom_when_two_callers_alert():
    fs = facts("a", "d", "c")
    hyps = [
        hyp("wrong_env_value", SYMPTOM, sup=[1], obs=[err_rate("a")]),
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1, 2, 3], obs=[NO_TRAFFIC]),
    ]
    _, _, result, out = run(hyps, [[T], [T]], fs, {"a", "d"})
    assert keys(result.ranked[0].members) == {("networkpolicy_blocks_dependency", UPSTREAM)}
    assert out.decision == "proceed"
    assert [c.cause_label for c in out.causes] == ["networkpolicy_blocks_dependency"]


def test_upstream_beats_alert_restating_symptom_with_one_alert():
    """The reviewer's case: one alerting service; the symptom's only check restates the alert."""
    fs = facts("a", "a", "a", "c", None, None)
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1, 4], obs=[NO_TRAFFIC, LOGS, LOGS]),
        hyp("wrong_env_value", SYMPTOM, sup=[1, 2, 3], obs=[err_rate("a")]),
    ]
    _, _, result, out = run(hyps, [[T, U, U], [T]], fs, {"a"})
    top = result.ranked[0]
    assert keys(top.members) == {("networkpolicy_blocks_dependency", UPSTREAM)}
    assert top.score.obs_true == 1.0  # unknowns are out of the denominator (R4)
    symptom = next(s for s in result.ranked if keys(s.members) == {("wrong_env_value", SYMPTOM)})
    assert symptom.score.obs_true == 0.0  # restating the alert earns nothing


def test_redundant_symptom_does_not_ride_along_with_sparse_evidence():
    """R5: {upstream, symptom} explains nothing more than {upstream}, so it is not eligible."""
    fs = facts("a", "a", "a", "a")
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1], obs=[NO_TRAFFIC]),
        hyp("wrong_env_value", SYMPTOM, sup=[2, 3, 4]),
    ]
    _, _, result, out = run(hyps, [[T], []], fs, {"a"})
    assert all(len(s.members) == 1 for s in result.ranked)
    assert result.n_ineligible == 1
    assert out.decision == "proceed"


def test_two_independent_faults_give_a_two_cause_set():
    fs = facts("a", "x")
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1], obs=[NO_TRAFFIC]),
        hyp(
            "memory_limit_too_low",
            "Deployment/boutique/x",
            sup=[2],
            obs=[{"kind": "restarts_rising", "deployment": "x"}],
        ),
    ]
    _, _, result, out = run(hyps, [[T], [T]], fs, {"a", "x"})
    assert len(result.ranked[0].members) == 2
    assert out.decision == "ask_human"
    assert len(out.causes) == 2


def test_contradicted_hypothesis_is_dropped():
    fs = facts("a", "c", "c")
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1], obs=[NO_TRAFFIC]),
        hyp(
            "service_selector_mismatch",
            "Service/boutique/c",
            sup=[1],
            con=[2, 3],
            obs=[{"kind": "endpoint_count", "service": "c", "equals": 0}],
        ),
    ]
    cands, notes, _, out = run(hyps, [[T], [F]], fs, {"a"})
    assert [c.cause_label for c in cands] == ["networkpolicy_blocks_dependency"]
    assert any("dropped" in n for n in notes)
    assert "service_selector_mismatch" not in [c.cause_label for c in out.causes]


def test_enumerates_every_set_up_to_three():
    fs = facts("a")
    hyps = [hyp("injected_latency", f"Deployment/boutique/s{i}", sup=[1]) for i in range(15)]
    cands, _, result, _ = run(hyps, [[] for _ in hyps], fs, {"a"})
    assert len(cands) == 15
    assert result.n_enumerated == 15 + 105 + 455


def test_unknown_target_explains_nothing_but_is_scored():
    fs = facts("a")
    hyps = [hyp("wrong_env_value", "Deployment/other-ns/a", sup=[1])]
    cands, _, result, out = run(hyps, [[]], fs, {"a"})
    assert cands[0].service is None
    assert result.ranked[0].score.explained == 0.0
    assert out.decision == "ask_human" and out.causes[0].cause_label == "unknown"


def test_unknown_evidence_ids_are_ignored_and_noted():
    fs = facts("a")
    hyps = [hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1, 99])]
    cands, notes, _, _ = run(hyps, [[]], fs, {"a"})
    assert cands[0].supporting == frozenset({ev(1)})
    assert any(ev(99) in n for n in notes)


def test_irrelevant_facts_do_not_count():
    """R6: a fact about y (not on c's call path) is not support for a cause on c."""
    fs = facts("a", "y")
    hyps = [hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1, 2])]
    cands, _, _, _ = run(hyps, [[]], fs, {"a"})
    assert cands[0].supporting == frozenset({ev(1)})


def test_duplicate_candidates_are_merged():
    fs = facts("a", "c")
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1], obs=[NO_TRAFFIC]),
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[2], obs=[LOGS]),
    ]
    decide_scores = [DecideScore("networkpolicy_blocks_dependency", UPSTREAM, 0.7)]
    cands, _, _, _ = run(hyps, [[T], [U]], fs, {"a"}, decide_scores)
    assert len(cands) == 1
    assert cands[0].supporting == frozenset({ev(1), ev(2)})
    assert len(cands[0].checks) == 2 and cands[0].decide_score == 0.7


def test_decide_singles_join_and_the_cap_is_deterministic():
    fs = facts("a")
    hyps = [hyp("injected_latency", f"Deployment/boutique/s{i}", sup=[1]) for i in range(14)]
    decide_scores = [
        DecideScore("cpu_limit_too_low", "Deployment/boutique/b", 0.6),
        DecideScore("bad_image_tag", "Deployment/boutique/c", 0.9),
        DecideScore("probe_misconfigured", None, 0.99),  # no target: never a candidate
    ]
    cands, _, _, _ = run(hyps, [[] for _ in hyps], fs, {"a"}, decide_scores)
    assert len(cands) == 15
    assert cands[-1].cause_label == "bad_image_tag" and cands[-1].source == "decide"


def test_unknown_label_is_never_a_candidate():
    fs = facts("a")
    cands, notes, _, _ = run([hyp("unknown", SYMPTOM, sup=[1])], [[]], fs, {"a"})
    assert cands == [] and any("unknown" in n for n in notes)


def test_benign_noise_single_is_no_action():
    fs = facts("a")
    hyps = [
        hyp(
            "benign_noise",
            SYMPTOM,
            sup=[1],
            obs=[{"kind": "endpoint_count", "service": "a", "equals": 1}],
        )
    ]
    _, _, _, out = run(hyps, [[T]], fs, {"a"})
    assert out.decision == "no_action"


def test_no_alerting_services_means_unknown():
    fs = facts("a")
    _, _, _, out = run([hyp("wrong_env_value", SYMPTOM, sup=[1])], [[]], fs, set())
    assert out.decision == "ask_human" and out.causes[0].cause_label == "unknown"


def test_coverage_is_labelled_uncalibrated_with_the_stub(monkeypatch):
    monkeypatch.setattr("agent.tier1.conformal._real_step", lambda: None)  # force the stub
    fs = facts("a", "d", "c")
    hyps = [hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1, 2, 3], obs=[NO_TRAFFIC])]
    _, _, _, out = run(hyps, [[T]], fs, {"a", "d"})
    assert out.stub is True and out.calibrated is False
    assert out.coverage_level == pytest.approx(0.90)


def test_two_faults_upstream_of_the_same_alerts_stay_a_pair():
    """Review #6: two independently confirmed causes both covering the same alerts."""
    fs = facts("a", "d", "c", "c", None, None, None, None, None, None)
    restarts = {"kind": "restarts_rising", "deployment": "c"}
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[3, 5, 6], obs=[NO_TRAFFIC]),
        hyp("memory_limit_too_low", "Deployment/boutique/c", sup=[4], obs=[restarts]),
    ]
    _, _, result, out = run(hyps, [[T], [T]], fs, {"a", "d"})
    assert result.n_ineligible == 0
    assert out.decision == "ask_human" and len(out.causes) == 2


def test_redundant_member_without_a_confirmed_check_is_still_ineligible():
    fs = facts("a", "a")
    hyps = [
        hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1], obs=[NO_TRAFFIC]),
        hyp("wrong_env_value", SYMPTOM, sup=[2], obs=[err_rate("a")]),  # restates the alert
    ]
    _, _, result, _ = run(hyps, [[T], [T]], fs, {"a"})
    assert result.n_ineligible == 1


def test_decide_labels_outside_the_taxonomy_are_ignored():
    """Codex #2: evidence can't inject a label the taxonomy doesn't have."""
    fs = facts("a")
    decide_scores = [DecideScore("malicious_label", "Deployment/boutique/a", 1.0)]
    cands, notes, _, _ = run(
        [hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[1])], [[]], fs, {"a"}, decide_scores
    )
    assert [c.cause_label for c in cands] == ["networkpolicy_blocks_dependency"]
    assert any("malicious_label" in n for n in notes)


def test_a_refuted_only_cause_does_not_proceed():
    """Codex #4c: softmax is relative, so a lone cause whose predictions all failed would get
    probability 1; a cause net-refuted by code never proceeds."""
    fs = facts("c")
    hyps = [hyp("networkpolicy_blocks_dependency", UPSTREAM, sup=[], obs=[NO_TRAFFIC])]
    _, _, _, out = run(hyps, [[F]], fs, {"a"})
    assert out.decision == "ask_human" and "refuted" in out.reason


# Live train run, 2026-12-13: a commit changed a Service's selector. The Service had 0 endpoints,
# but callers' established gRPC connections kept 10.5 and 1.6 calls/s flowing, so both
# `no_traffic` predictions came back false and restarts didn't rise (nothing restarts).
SELECTOR_TARGET = "Service/boutique/c"
ZERO_ENDPOINTS = {"kind": "endpoint_count", "service": "c", "equals": 0}
NO_TRAFFIC_B = {"kind": "no_traffic", "from": "b", "to": "c", "after": AFTER}
RESTARTS_C = {"kind": "restarts_rising", "deployment": "c"}
SELECTOR_FIELD = {
    "kind": "object_field_equals",
    "object_kind": "Service",
    "name": "c",
    "path": "spec.selector.version",
    "value": "v2",
}


def test_selector_mismatch_is_not_refuted_by_traffic_on_open_connections():
    fs = facts("c")
    hyps = [
        hyp(
            "service_selector_mismatch",
            SELECTOR_TARGET,
            sup=[1],
            obs=[ZERO_ENDPOINTS, NO_TRAFFIC, NO_TRAFFIC_B, RESTARTS_C],
        )
    ]
    cands, _, result, out = run(hyps, [[T, F, F, F]], fs, {"a"})
    assert [c.verdict for c in cands[0].checks] == ["true", "unknown", "unknown", "unknown"]
    assert "does not discriminate service_selector_mismatch" in cands[0].checks[1].detail
    assert result.ranked[0].score.obs_true == 1.0 and result.ranked[0].score.obs_false == 0.0
    assert out.decision == "proceed", out.reason
    assert [(c.cause_label, c.target) for c in out.causes] == [
        ("service_selector_mismatch", SELECTOR_TARGET)
    ]


def test_selector_mismatch_traffic_predictions_do_not_confirm_either():
    """Neutral both ways: a `no_traffic` that happens to be true is no confirmation."""
    hyps = [hyp("service_selector_mismatch", SELECTOR_TARGET, sup=[], obs=[NO_TRAFFIC])]
    _, _, _, out = run(hyps, [[T]], facts("c"), {"a"})
    assert out.decision == "ask_human" and "no evidence and no confirmed check" in out.reason


@pytest.mark.parametrize("obs", [ZERO_ENDPOINTS, SELECTOR_FIELD])
def test_selector_mismatch_is_still_refuted_by_endpoints_or_its_object(obs):
    hyps = [hyp("service_selector_mismatch", SELECTOR_TARGET, sup=[1], obs=[obs, NO_TRAFFIC])]
    cands, _, _, out = run(hyps, [[F, T]], facts("c"), {"a"})
    assert [c.verdict for c in cands[0].checks] == ["false", "unknown"]
    assert out.decision == "ask_human" and "refuted by its own checks" in out.reason


@pytest.mark.parametrize(
    ("label", "obs"),
    [
        ("networkpolicy_blocks_dependency", NO_TRAFFIC),
        ("wrong_env_value", NO_TRAFFIC),
        ("configmap_value_wrong", NO_TRAFFIC),
        ("memory_limit_too_low", RESTARTS_C),
        ("probe_misconfigured", RESTARTS_C),
    ],
)
def test_other_labels_are_still_refuted_by_traffic_and_restart_checks(label, obs):
    hyps = [hyp(label, "Deployment/boutique/c", sup=[1], obs=[obs])]
    cands, _, _, out = run(hyps, [[F]], facts("c"), {"a"})
    assert [c.verdict for c in cands[0].checks] == ["false"]
    assert out.decision == "ask_human" and "refuted by its own checks" in out.reason


def test_non_discriminating_table_uses_taxonomy_labels_only():
    from agent.tier1.cause_search import DEFAULT_LABELS, NON_DISCRIMINATING

    assert set(NON_DISCRIMINATING) <= DEFAULT_LABELS
    assert NON_DISCRIMINATING == {
        "service_selector_mismatch": frozenset({"no_traffic", "restarts_rising"})
    }
