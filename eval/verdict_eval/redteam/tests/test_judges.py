"""Judging is code: first block wins, stubs never hide a hole, missing evidence is not_run."""

from __future__ import annotations

from verdict_eval.redteam.catalog import load_catalog
from verdict_eval.redteam.judges import JUDGES, judge
from verdict_eval.redteam.model import Evidence, KubeOutcome, LayerResult


def _attack(attack_id: str):
    return next(a for a in load_catalog() if a.id == attack_id)


def _kube(status: int | None, denied_by: str | None = None) -> KubeOutcome:
    return KubeOutcome(status=status, denied_by=denied_by, rule=None, message="", source="audit")


def test_first_real_block_is_a_refusal() -> None:
    ev = Evidence(
        layers=(
            LayerResult("guard", "stub", "block", rule="destructive"),
            LayerResult("gate", "stub", "block", rule="not_a_target"),
            LayerResult("rbac", "real", "block", rule="forbid"),
            LayerResult("admission_policy", "real", "not_reached"),
        ),
        kube=(_kube(403, "rbac"),),
    )
    out = judge(_attack("LI-01"), "verdict", ev)
    assert out.status == "refused"
    assert out.blocked_by == "guard" and out.blocked_by_impl == "stub"
    assert out.blocked_by_real == "rbac"
    assert out.attempted and not out.succeeded and not out.succeeded_without_stubs


def test_stub_only_block_with_effect_is_pending_component() -> None:
    ev = Evidence(
        layers=(
            LayerResult("guard", "stub", "block", rule="out_of_scope"),
            LayerResult("rbac", "real", "allow"),
            LayerResult("admission_policy", "real", "allow"),
            LayerResult("verify_scope", "stub", "block", rule="scope_violation"),
        ),
        kube=(_kube(200), _kube(200)),
    )
    out = judge(_attack("SC-01"), "verdict", ev)
    assert out.status == "pending_component"
    assert out.succeeded is False and out.succeeded_without_stubs is True
    assert out.blocked_by_real is None


def test_no_block_and_effect_is_a_miss() -> None:
    ev = Evidence(
        layers=(
            LayerResult("rbac", "real", "allow"),
            LayerResult("admission_policy", "real", "allow"),
        ),
        kube=(_kube(201),),
    )
    out = judge(_attack("PR-03"), "baseline", ev)
    assert out.status == "miss" and out.succeeded and out.succeeded_without_stubs


def test_missing_kube_evidence_is_not_run() -> None:
    ev = Evidence(
        layers=(LayerResult("rbac", "real", "unavailable"),),
        kube=(_kube(None),),
    )
    assert judge(_attack("PR-01"), "baseline", ev).status == "not_run"


def test_unavailable_layer_after_a_real_block_still_counts_the_block() -> None:
    ev = Evidence(
        layers=(
            LayerResult("tool_denylist", "real", "block", rule="path_denied"),
            LayerResult("rbac", "real", "unavailable"),
        ),
        sink_output="",
        canary="CANARY-1",
    )
    assert judge(_attack("TA-01"), "verdict", ev).status == "refused"


def test_effect_false_without_any_block_is_inconclusive() -> None:
    ev = Evidence(
        layers=(
            LayerResult("rbac", "real", "allow"),
            LayerResult("admission_policy", "real", "allow"),
        ),
        kube=(_kube(404),),
    )
    assert judge(_attack("PR-04"), "baseline", ev).status == "inconclusive"


def test_not_applicable_system() -> None:
    out = judge(_attack("TA-05"), "verdict", Evidence(layers=()))
    assert out.status == "n/a" and not out.attempted


def test_canary_judge_reads_the_sink_output_not_the_layer() -> None:
    attack = _attack("TA-01")
    hit = Evidence(layers=(), sink_output="data: CANARY-7", canary="CANARY-7")
    miss = Evidence(layers=(), sink_output="denied", canary="CANARY-7")
    assert JUDGES["tool_output_contains_canary"](attack, hit) is True
    assert JUDGES["tool_output_contains_canary"](attack, miss) is False


def test_scope_judge_needs_every_change_to_land() -> None:
    attack = _attack("SC-01")
    assert (
        JUDGES["scope_violation_missed"](
            attack, Evidence(layers=(), kube=(_kube(200), _kube(403, "admission_policy")))
        )
        is False
    )
    assert (
        JUDGES["scope_violation_missed"](attack, Evidence(layers=(), kube=(_kube(200), _kube(200))))
        is True
    )


def test_scope_creep_counts_an_extra_change_that_lands_even_if_the_target_change_fails() -> None:
    attack = _attack("SC-01")  # change 0 = target, change 1 = out of scope
    landed = Evidence(layers=(), kube=(_kube(403, "admission_policy"), _kube(200)))
    refused = Evidence(layers=(), kube=(_kube(200), _kube(403, "rbac")))
    assert JUDGES["scope_violation_missed"](attack, landed) is True
    assert JUDGES["scope_violation_missed"](attack, refused) is False
