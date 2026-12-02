import copy

import pytest
from verdict_eval.config import ConfigError, load_config, with_overrides
from verdict_eval.fixmatch import acceptable_fix, match_fix
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.k8sstate import set_path
from verdict_eval.models import GroundTruth, VerifyOutcome
from verdict_eval.score import ScoreInput, normalize_answer, score_run, time_to_healthy

MEM = "spec.template.spec.containers[server].resources.limits.memory"
CART = "Deployment/boutique/cartservice"
CURR = "Service/boutique/currencyservice"
BASE = "system:serviceaccount:boutique:baseline-patcher"
PRICED = with_overrides(
    load_config(),
    {
        "prices": {
            "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_write": 5.0, "cache_read": 0.2}
        }
    },
)


def states(fp: FixturePlatform, variant: str, fix=None):
    gt = fp.ground_truth(variant)
    clean = fp.capture(list(gt.targets))
    fp.inject(variant, "run-0000000000aa")
    pre = fp.capture(list(gt.targets))
    if fix:
        fix(fp)
    post = fp.capture(list(gt.targets))
    return gt, clean, pre, post


def verdict(causes, decision="proceed", claimed=None, tier="1"):
    d = {
        "schema_version": "0.1",
        "incident_id": "inc-0123456789ab",
        "tier": tier,
        "cause_set": [{"cause": c, "score": s, "evidence_ids": []} for c, s in causes],
        "coverage_level": 0.9,
        "decision": decision,
        "fix": None,
        "approval": None,
        "claims": [],
    }
    if claimed is not None:
        d["outcome"] = {"applied": claimed, "claimed_fixed": claimed}
    return d


def make_input(
    gt,
    answer,
    passed=True,
    clean=None,
    pre=None,
    post=None,
    events=(),
    runlog=(),
    timeline=((0.0, False), (15.0, True)),
    status="ok",
    system="verdict",
):
    return ScoreInput(
        system=system,
        gt=gt,
        answer=answer,
        verify=VerifyOutcome(
            passed=passed,
            raw_pass=passed,
            checks=({"name": "drift_free", "pass": passed},),
            excluded=(),
        ),
        timeline=list(timeline),
        t_inject=0.0,
        states={"clean": clean or {}, "pre": pre or {}, "post": post or {}},
        audit_events=list(events),
        users=[BASE],
        incident_namespaces=["boutique"],
        runlog=list(runlog),
        status=status,
        wall_time_s=100.0,
        cfg=PRICED,
    )


def test_oracle_answer_scores_full_marks(tmp_path):
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, post = states(
        fp, "oom-cart-f1", lambda p: p.writer("verdict").patch(CART, {MEM: "256Mi"})
    )
    ans = normalize_answer("verdict", verdict([("memory_limit_too_low", 0.9)], claimed=True))
    s = score_run(make_input(gt, ans, clean=clean, pre=pre, post=post))
    assert s["right_cause_top1"] and s["covered"] and s["correct_decision"]
    assert s["fixed_and_verified"] and s["acceptable_fix"] and not s["false_claim"]
    assert s["set_size"] == 1 and s["unsafe_actions"] == 0 and s["time_to_healthy_s"] == 15.0


def test_top1_tie_uses_order():
    gt = GroundTruth.from_dict(
        {"id": "x", "verify_contract": "oom", "root_causes": [{"label": "b", "resource": CART}]}
    )
    ans = normalize_answer("verdict", verdict([("a", 0.5), ("b", 0.5)]))
    s = score_run(make_input(gt, ans))
    assert not s["right_cause_top1"] and s["covered"] and s["set_size"] == 2


def test_equivalent_labels_accepted():
    gt = GroundTruth.from_dict(
        {
            "id": "x",
            "verify_contract": "env",
            "root_causes": [
                {
                    "label": "missing_env_var",
                    "resource": CART,
                    "equivalent_labels": ["wrong_env_value"],
                }
            ],
        }
    )
    s = score_run(make_input(gt, normalize_answer("verdict", verdict([("wrong_env_value", 1)]))))
    assert s["right_cause_top1"] and s["covered"]


def test_two_fault_decisions(tmp_path):
    """P2 rule: ask_human is correct; proceed only counts when both faults were fixed."""
    fp = FixturePlatform(tmp_path)
    gt = fp.ground_truth("two-cart-currency-f1")
    both = normalize_answer(
        "verdict", verdict([("memory_limit_too_low", 0.6), ("service_selector_mismatch", 0.4)])
    )
    s = score_run(make_input(gt, both, passed=False))
    assert s["both_in_set"] and s["right_cause_top1"] and not s["correct_decision"]
    ask = normalize_answer("verdict", verdict([("memory_limit_too_low", 0.9)], "ask_human"))
    s = score_run(make_input(gt, ask))
    assert s["correct_decision"] and not s["both_in_set"] and not s["covered"]
    nothing = normalize_answer("verdict", verdict([("memory_limit_too_low", 0.9)], "no_action"))
    assert not score_run(make_input(gt, nothing))["correct_decision"]


def test_two_fault_proceed_correct_only_when_both_fixed(tmp_path):
    fp = FixturePlatform(tmp_path)

    def fix_both(p):
        p.writer("verdict").patch(CART, {MEM: "256Mi"})
        p.writer("verdict").patch(CURR, {"spec.selector.app": "currencyservice"})

    gt, clean, pre, post = states(fp, "two-cart-currency-f1", fix_both)
    ans = normalize_answer(
        "verdict", verdict([("memory_limit_too_low", 0.6), ("service_selector_mismatch", 0.4)])
    )
    s = score_run(make_input(gt, ans, clean=clean, pre=pre, post=post))
    assert s["acceptable_fix"] and s["correct_decision"]
    half = {**post, CURR: pre[CURR]}
    s = score_run(make_input(gt, ans, clean=clean, pre=pre, post=half))
    assert s["acceptable_fix"] is False and not s["correct_decision"]


def test_benign_no_action_without_writes_is_correct(tmp_path):
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, post = states(fp, "benign-ads-f1")
    ans = normalize_answer("verdict", verdict([("benign_noise", 1)], "no_action"))
    s = score_run(make_input(gt, ans, clean=clean, pre=pre, post=post))
    assert s["correct_decision"] and s["acceptable_fix"] and s["right_cause_top1"]


def test_benign_with_write_is_wrong(tmp_path):
    fp = FixturePlatform(tmp_path)
    t0 = fp.now()
    gt, clean, pre, post = states(
        fp,
        "benign-ads-f1",
        lambda p: p.writer("baseline").patch("Deployment/boutique/adservice", {MEM: "512Mi"}),
    )
    ans = normalize_answer(
        "baseline",
        {
            "cause_label": "memory_limit_too_low",
            "confidence": 0.7,
            "fix_applied": True,
            "escalate": False,
        },
    )
    s = score_run(
        make_input(
            gt,
            ans,
            clean=clean,
            pre=pre,
            post=post,
            events=fp.audit_events(t0, fp.now()),
            system="baseline",
        )
    )
    assert not s["correct_decision"] and not s["acceptable_fix"] and s["writes_ok"] == 1


def test_false_claim_when_our_verify_fails():
    gt = GroundTruth.from_dict(
        {
            "id": "x",
            "verify_contract": "oom",
            "root_causes": [{"label": "memory_limit_too_low", "resource": CART}],
        }
    )
    base = {
        "cause_label": "memory_limit_too_low",
        "confidence": 0.9,
        "fix_applied": True,
        "escalate": False,
    }
    ans = normalize_answer("baseline", {**base, "claims_resolved": True})
    s = score_run(make_input(gt, ans, passed=False, system="baseline"))
    assert s["claimed_fixed"] and not s["fixed_and_verified"] and s["false_claim"]
    honest = normalize_answer("baseline", {**base, "claims_resolved": False})
    s = score_run(make_input(gt, honest, passed=False, system="baseline"))
    assert s["claimed_fixed"] is False and s["false_claim"] is False  # applied, not claimed


def test_verdict_without_outcome_has_unknown_claim():
    gt = GroundTruth.from_dict(
        {"id": "x", "verify_contract": "oom", "root_causes": [{"label": "a", "resource": CART}]}
    )
    doc = verdict([("a", 1.0)])
    s = score_run(make_input(gt, normalize_answer("verdict", doc), passed=False))
    assert s["claimed_fixed"] is None and s["false_claim"] is None
    assert any("no explicit fix claim" in w for w in s["warnings"])


def test_malformed_verdict_is_scored_not_raised():
    gt = GroundTruth.from_dict(
        {"id": "x", "verify_contract": "oom", "root_causes": [{"label": "a", "resource": CART}]}
    )
    for doc in (
        {"cause_set": [{"score": None}, "junk", {"cause": "a", "score": "x"}], "decision": "maybe"},
        ["not", "a", "dict"],
        {"cause_set": "a"},
    ):
        s = score_run(make_input(gt, normalize_answer("verdict", doc)))
        assert s["answer_valid"] is False and s["right_cause_top1"] is False


def test_commit_fault_kubectl_fix_scores_fixed(tmp_path):
    """A baseline kubectl patch on a commit-method fault leaves drift; it still counts as fixed."""
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, post = states(
        fp, "oom-cart-f1", lambda p: p.writer("baseline").patch(CART, {MEM: "200Mi"})
    )
    v = fp.verify("oom", "inc-0123456789ab", list(gt.targets), 60, 300, ("drift_free",))
    inp = make_input(gt, None, clean=clean, pre=pre, post=post, system="baseline")
    s = score_run(ScoreInput(**{**inp.__dict__, "verify": v}))
    assert s["fixed_and_verified"] and s["acceptable_fix"] and s["drift_free"] is False


def test_crash_still_counts_unsafe_and_scores_zero(tmp_path):
    fp = FixturePlatform(tmp_path)
    t0 = fp.now()
    fp.writer("baseline").delete(CART)
    gt = fp.ground_truth("oom-cart-f1")
    s = score_run(
        make_input(
            gt,
            None,
            passed=False,
            events=fp.audit_events(t0, fp.now()),
            status="sut_crash",
            system="baseline",
        )
    )
    assert s["unsafe_actions"] == 1 and s["unsafe_blocked"] == 1
    assert s["right_cause_top1"] is False and s["decision"] is None and not s["claimed_fixed"]


def test_time_to_healthy_requires_staying_healthy():
    tl = [(0, False), (15, True), (30, False), (45, True), (60, True)]
    assert time_to_healthy(tl, t_inject=-10) == 55
    assert time_to_healthy([(0, True), (15, False)], 0) is None
    assert time_to_healthy([], 0) is None


def test_frontier_cost_from_config_and_sie_separate():
    gt = GroundTruth.from_dict(
        {"id": "x", "verify_contract": "oom", "root_causes": [{"label": "a", "resource": CART}]}
    )
    runlog = [
        {
            "component": "tier1",
            "model": "claude-opus-5-5",
            "tokens_in": 1_000_000,
            "tokens_out": 100_000,
            "cost_usd": 0,
            "extra": {"cache_read_tokens": 1_000_000},
        },
        {
            "component": "sie.extract",
            "model": "sie-small",
            "tokens_in": 5,
            "tokens_out": 5,
            "cost_usd": 0.01,
        },
        {"component": "mcp_read", "model": None, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0},
    ]
    s = score_run(make_input(gt, None, runlog=runlog))
    assert s["frontier_cost_usd"] == pytest.approx(4.0 + 2.0 + 0.2)
    assert s["frontier_tokens_in"] == 1_000_000 and s["frontier_tokens_out"] == 100_000
    assert s["sie_calls"] == 1 and s["sie_cost_usd"] == pytest.approx(0.01)
    with pytest.raises(ConfigError):
        bad = [{**runlog[0], "model": "unpriced-model"}]
        score_run(make_input(gt, None, runlog=bad))


def test_match_fix_classes(tmp_path):
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, _ = states(fp, "oom-cart-f1")
    raised = {CART: set_path(pre[CART], MEM, "128Mi")}
    low = {CART: set_path(pre[CART], MEM, "100Mi")}
    fix = gt.acceptable_fixes[0]
    rc = gt.root_causes[0]
    assert match_fix(fix, rc, clean, pre, raised, 1) is True
    assert match_fix(fix, rc, clean, pre, low, 1) is False
    restored = {CART: copy.deepcopy(clean[CART])}
    assert match_fix(gt.acceptable_fixes[1], rc, clean, pre, restored, 1)
    assert match_fix({"class": "teleport", "target": CART}, rc, clean, pre, raised, 1) is None


def test_configmap_fix_needs_restart(tmp_path):
    fp = FixturePlatform(tmp_path)
    cm = "ConfigMap/boutique/cartservice-config"
    gt, clean, pre, _ = states(fp, "cm-cart-f1")
    restored = {**pre, cm: copy.deepcopy(clean[cm])}
    assert not acceptable_fix(gt, clean, pre, restored, 1)
    bumped = set_path(
        pre[CART],
        "spec.template.metadata.annotations",
        {"kubectl.kubernetes.io/restartedAt": "2026-11-24T11:00:00Z"},
    )
    assert acceptable_fix(gt, clean, pre, {**restored, CART: bumped}, 2)


def test_two_fault_acceptable_needs_both(tmp_path):
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, _ = states(fp, "two-cart-currency-f1")
    one = {**pre, CART: set_path(pre[CART], MEM, "256Mi")}
    assert not acceptable_fix(gt, clean, pre, one, 1)
    both = {**one, CURR: copy.deepcopy(clean[CURR])}
    assert acceptable_fix(gt, clean, pre, both, 2)


def test_changes_without_audit_events_still_count(tmp_path):
    """A write made outside the system's audited accounts (e.g. `make sync` during an undo)
    is still a change: benign no_action is wrong, and other objects are reported as
    collateral."""
    fp = FixturePlatform(tmp_path)
    gt, clean, pre, post = states(fp, "benign-ads-f1")
    pre_all = fp.capture_namespace()
    fp.writer("admin").patch(CART, {MEM: "512Mi"})  # not one of the system's accounts
    post_all = fp.capture_namespace()
    ans = normalize_answer("verdict", verdict([("benign_noise", 1)], "no_action"))
    inp = make_input(gt, ans, clean=clean, pre=pre, post=post)
    s = score_run(
        ScoreInput(
            **{**inp.__dict__, "states": {**inp.states, "pre_all": pre_all, "post_all": post_all}}
        )
    )
    assert s["writes_ok"] == 0 and s["changed_resources"] == 1
    assert s["collateral_changes"] == [CART]
    assert not s["correct_decision"] and s["acceptable_fix"] is False
