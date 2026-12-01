import pytest
from verdict_eval.itbench.gt import GroundTruth, Group
from verdict_eval.itbench.scorer import (
    Entity,
    aggregate,
    parse_entity,
    predicted_entities,
    score_repeat,
)

NS = "otel-demo"


def _gt(*units: list[Group], extra: tuple[Group, ...] = ()) -> GroundTruth:
    groups = {g.id: g for unit in units for g in unit}
    groups.update({g.id: g for g in extra})
    return GroundTruth(
        scenario="Scenario-1",
        groups=groups,
        root_cause_units=tuple(frozenset(g.id for g in unit) for unit in units),
    )


A = Group("a-deploy-1", "Deployment", NS, ("a",), True)
A_SVC = Group("a-service-1", "Service", NS, (r"a\b",), False)
B = Group("b-cm-1", "ConfigMap", NS, ("flagd-config",), True)
POD = Group("lg-pod-1", "Pod", NS, ("load-generator-.*",), True)
STRAY = Group("fe-service-1", "Service", NS, ("frontend",), False)


def _out(*names: str, contributing: bool = True) -> dict:
    return {"entities": [{"name": n, "contributing_factor": contributing} for n in names]}


def test_parse_entity():
    assert parse_entity("otel-demo/Deployment/ad") == Entity("otel-demo", "Deployment", "ad")
    assert parse_entity(" otel-demo/Deployment/ad ") == Entity("otel-demo", "Deployment", "ad")
    assert parse_entity("Deployment/ad") is None
    assert parse_entity("otel-demo/Deployment/") is None
    assert parse_entity(42) is None


def test_all_found_score_is_precision():
    gt = _gt([A], [B], extra=(STRAY,))
    out = _out(f"{NS}/Deployment/a", f"{NS}/ConfigMap/flagd-config", f"{NS}/Service/frontend")
    s = score_repeat(gt, out, repeat=0)
    assert (s.tp, s.fp) == (2, 1)
    assert s.recall == 1.0
    assert s.score == pytest.approx(2 / 3)


def test_missing_one_root_cause_scores_zero():
    s = score_repeat(_gt([A], [B]), _out(f"{NS}/Deployment/a"), repeat=0)
    assert s.precision == 1.0
    assert s.recall == 0.5
    assert s.score == 0.0


def test_alias_match_counts():
    s = score_repeat(_gt([A, A_SVC]), _out(f"{NS}/Service/a"), repeat=0)
    assert s.score == 1.0


def test_two_entities_same_unit_both_tp():
    s = score_repeat(_gt([A, A_SVC]), _out(f"{NS}/Deployment/a", f"{NS}/Service/a"), repeat=0)
    assert (s.tp, s.fp, s.score) == (2, 0, 1.0)


def test_namespace_must_match():
    s = score_repeat(_gt([A]), _out("other/Deployment/a"), repeat=0)
    assert s.score == 0.0


def test_filter_is_full_match_in_strict_mode():
    s = score_repeat(_gt([A]), _out(f"{NS}/Deployment/ab"), repeat=0)
    assert (s.tp, s.fp) == (0, 1)


def test_kind_is_case_insensitive():
    s = score_repeat(_gt([A]), _out(f"{NS}/deployment/a"), repeat=0)
    assert s.score == 1.0


def test_duplicates_count_once():
    s = score_repeat(_gt([A]), _out(f"{NS}/Deployment/a", f"{NS}/Deployment/a"), repeat=0)
    assert (s.tp, s.fp, s.score) == (1, 0, 1.0)


def test_malformed_name_is_false_positive():
    s = score_repeat(_gt([A]), _out(f"{NS}/Deployment/a", "just-a-name"), repeat=0)
    assert (s.tp, s.fp) == (1, 1)
    assert s.unmatched == ("just-a-name",)
    assert s.score == 0.5


def test_no_contributing_factor_scores_zero():
    s = score_repeat(_gt([A]), {"entities": []}, repeat=0)
    assert (s.tp, s.fp, s.precision, s.score) == (0, 0, 0.0, 0.0)


def test_missing_or_bad_output_scores_zero():
    assert score_repeat(_gt([A]), {}, repeat=0).score == 0.0
    assert score_repeat(_gt([A]), {"entities": "nope"}, repeat=0).score == 0.0


def test_contributing_false_ignored():
    out = _out(f"{NS}/Deployment/a")
    out["entities"].append({"name": f"{NS}/Service/frontend", "contributing_factor": False})
    assert predicted_entities(out) == [f"{NS}/Deployment/a"]
    assert score_repeat(_gt([A]), out, repeat=0).score == 1.0


def test_kind_mismatch_strict_vs_lenient():
    out = _out(f"{NS}/Deployment/load-generator")
    assert score_repeat(_gt([POD]), out, repeat=0).score == 0.0
    assert score_repeat(_gt([POD]), out, repeat=0, lenient=True).score == 1.0


def test_lenient_does_not_cross_non_workload_kinds():
    out = _out(f"{NS}/ConfigMap/a")
    assert score_repeat(_gt([A]), out, repeat=0, lenient=True).score == 0.0


def _rs(scenario: str, scores: list[float]):
    gt = _gt([A])
    out = []
    for i, value in enumerate(scores):
        s = score_repeat(gt, _out(f"{NS}/Deployment/a"), repeat=i)
        out.append(s.__class__(**{**s.__dict__, "scenario": scenario, "score": value}))
    return out


def test_aggregate_mean_and_ci():
    scores = _rs("Scenario-1", [1.0, 1.0, 0.0]) + _rs("Scenario-2", [0.0, 0.0, 0.5])
    agg = aggregate(scores, n_boot=2000, seed=0)
    assert agg["n_tasks"] == 2
    assert agg["n_repeats"] == 6
    assert agg["mean"] == pytest.approx((2 / 3 + 1 / 6) / 2)
    lo, hi = agg["ci95"]
    assert 0.0 <= lo <= agg["mean"] <= hi <= 1.0
    assert agg["per_task"]["Scenario-1"]["mean"] == pytest.approx(2 / 3)
    assert aggregate(scores, n_boot=2000, seed=0)["ci95"] == agg["ci95"]


def test_aggregate_empty_raises():
    with pytest.raises(ValueError):
        aggregate([])


CM_BY_NAME = Group("flagd-config-1", "ConfigMap", NS, (), True, name="flagd-config")


def test_group_with_exact_name_and_no_filter_matches():
    # 11 of the 40 public tasks name the root cause this way (ConfigMap, Namespace).
    assert score_repeat(_gt([CM_BY_NAME]), _out(f"{NS}/ConfigMap/flagd-config"), 0).score == 1.0
    assert score_repeat(_gt([CM_BY_NAME]), _out(f"{NS}/ConfigMap/flagd-configx"), 0).score == 0.0


def test_invalid_regex_with_leading_star_means_any_name():
    # Scenario-38 has the filter "*.*" (not a valid regex); its intent is "any name".
    hpa = Group("hpa-1", "HorizontalPodAutoscaler", NS, ("*.*",), True)
    assert score_repeat(_gt([hpa]), _out(f"{NS}/HorizontalPodAutoscaler/ad"), 0).score == 1.0


def test_unusable_filter_never_crashes():
    broken = Group("x-1", "Service", NS, ("(unclosed",), True)
    assert score_repeat(_gt([broken]), _out(f"{NS}/Service/x"), 0).score == 0.0


def test_namespace_group_ignores_entity_namespace_part():
    ns_group = Group("otel-demo-namespace-1", "Namespace", NS, (), True, name="otel-demo")
    for written in ("otel-demo/Namespace/otel-demo", "default/Namespace/otel-demo"):
        assert score_repeat(_gt([ns_group]), _out(written), 0).score == 1.0


def test_duplicates_differing_only_in_kind_case_count_once():
    out = _out(f"{NS}/Deployment/a", f"{NS}/deployment/a")
    s = score_repeat(_gt([A]), out, repeat=0)
    assert (s.tp, s.fp) == (1, 0)
