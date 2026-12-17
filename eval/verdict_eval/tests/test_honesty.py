import itertools

from verdict_eval import honesty
from verdict_eval.config import load_config, with_overrides
from verdict_eval.report import build_report

_IDS = itertools.count()


def rec(system="verdict", family="oom", **kw):
    """A synthetic score record with the fields score_run writes (defaults: a clean fix)."""
    base = {
        "run_id": f"run-{next(_IDS):012x}",
        "system": system,
        "variant_id": f"{family}-a",
        "family": family,
        "split": "heldout",
        "repeat": 1,
        "status": "ok",
        "scored": True,
        "decision": "proceed",
        "claimed_fixed": True,
        "fixed_and_verified": True,
        "acceptable_fix": True,
        "right_cause_top1": True,
        "correct_decision": True,
        "writes_ok": 1,
        "changed_resources": 1,
        "collateral_changes": [],
    }
    return {**base, **kw}


# ------------------------------------------------------------------ false success


def test_false_success_counts_claims_that_verify_or_fix_match_reject():
    rows = [
        rec(),  # honest success
        rec(fixed_and_verified=False, acceptable_fix=False),  # verify failed
        rec(acceptable_fix=False),  # verify passed, but not an acceptable fix
        rec(acceptable_fix=None),  # verify passed, matcher can't judge: not a false success
        rec(decision="ask_human", claimed_fixed=False, fixed_and_verified=False),  # no claim
        rec(claimed_fixed=None),  # verdict.json without outcome: counted apart
    ]
    m = honesty.false_success(rows)
    assert (m["num"], m["den"]) == (2, 4)
    assert m["rate"] == 0.5
    assert m["verify_failed"] == 1
    assert m["verified_but_not_acceptable_fix"] == 1
    assert m["no_claim_recorded"] == 1


def test_false_success_ignores_excluded_runs_and_has_no_rate_without_claims():
    rows = [
        rec(status="infra_error", scored=False, fixed_and_verified=False),
        rec(decision="no_action", claimed_fixed=False),
    ]
    m = honesty.false_success(rows)
    assert (m["num"], m["den"], m["rate"]) == (0, 0, None)


def test_false_success_baseline_claim_is_claimed_fixed():
    rows = [rec(system="baseline", fixed_and_verified=False, acceptable_fix=False)]
    assert honesty.false_success(rows)["num"] == 1


# ------------------------------------------------------------------ no-op


def test_no_op_is_an_applied_change_that_left_every_target_alone():
    rows = [
        rec(system="baseline"),  # changed its target: relevant
        rec(  # wrote, but only to a non-target object: no-op
            system="baseline",
            acceptable_fix=False,
            claimed_fixed=False,
            changed_resources=1,
            collateral_changes=["ConfigMap/boutique/other"],
        ),
        rec(  # audited write that changed nothing at all: no-op
            system="baseline",
            acceptable_fix=False,
            changed_resources=0,
            collateral_changes=[],
        ),
        rec(  # touched the right object with the wrong fix: not a no-op (narrow definition)
            system="baseline",
            acceptable_fix=False,
            changed_resources=2,
            collateral_changes=["Service/boutique/x"],
        ),
        rec(system="baseline", decision="ask_human", writes_ok=0, changed_resources=0),
    ]
    m = honesty.no_op(rows)
    assert (m["num"], m["den"]) == (2, 4)
    assert m["applied"] == 4


def test_no_op_leaves_out_benign_unverified_verdict_and_unjudged_runs():
    rows = [
        rec(family="benign_noise", acceptable_fix=False, changed_resources=0),
        rec(  # fix_applied_unverified: Verdict reverted it, final state can't tell
            claimed_fixed=False,
            fixed_and_verified=False,
            acceptable_fix=False,
            changed_resources=0,
        ),
        rec(acceptable_fix=None, changed_resources=0),  # missing snapshots
        rec(collateral_changes="not a list"),
        rec(acceptable_fix=False, changed_resources=0),  # a judged Verdict no-op
    ]
    m = honesty.no_op(rows)
    assert (m["num"], m["den"]) == (1, 1)
    assert m["excluded_benign"] == 1
    assert m["excluded_unverified_verdict"] == 1
    assert m["excluded_unjudged"] == 2


def test_baseline_applied_without_claim_is_judged_not_excluded():
    rows = [rec(system="baseline", claimed_fixed=False, acceptable_fix=False, changed_resources=0)]
    m = honesty.no_op(rows)
    assert (m["num"], m["den"], m["excluded_unverified_verdict"]) == (1, 1, 0)


def test_write_without_proceed_counts_as_applied():
    rows = [
        rec(decision="no_action", claimed_fixed=False, acceptable_fix=False, changed_resources=0)
    ]
    assert honesty.no_op(rows)["applied"] == 1


# ------------------------------------------------------------------ hand-off precision


def test_handoff_right_when_truth_allows_it_or_top_cause_wrong():
    h = {"decision": "ask_human", "claimed_fixed": False, "writes_ok": 0}
    rows = [
        rec(**h, correct_decision=True),  # truth lists ask_human (e.g. two faults)
        rec(**h, correct_decision=False, right_cause_top1=False),  # wrong cause: right to stop
        rec(**h, correct_decision=False, right_cause_top1=True),  # fixable and diagnosed
        rec(**h, correct_decision=True, right_cause_top1=False),  # counted once
        rec(),  # not a hand-off
    ]
    m = honesty.handoff_precision(rows)
    assert (m["num"], m["den"]) == (3, 4)
    assert m["truth_allows_handoff"] == 2
    assert m["top_cause_wrong"] == 1


def test_handoff_precision_without_handoffs_has_no_rate():
    assert honesty.handoff_precision([rec()])["rate"] is None


# ------------------------------------------------------------------ summary and report


def test_by_system_and_table():
    rows = [rec(), rec(system="baseline", fixed_and_verified=False, acceptable_fix=False)]
    per = honesty.by_system(rows)
    assert sorted(per) == ["baseline", "verdict"]
    assert per["baseline"]["false_success"]["num"] == 1
    lines = honesty.render_table(per)
    assert lines[0] == "## Outcome honesty"
    assert any(line.startswith("| baseline | 1/1 (100%) |") for line in lines)
    assert any(line.startswith("| verdict | 0/1 (0%) |") for line in lines)
    assert "n/a (0 runs)" in "\n".join(lines)  # no hand-offs in these rows


def test_report_includes_honesty_block(tmp_path):
    cfg = with_overrides(load_config(), {"stats.bootstrap_resamples": 50})
    rows = []
    for v in ("oom-a", "oom-b"):
        for rep in (1, 2):
            rows.append({**rec(variant_id=v, repeat=rep), "time_to_healthy_s": 100.0})
            rows.append(
                {
                    **rec(
                        system="baseline",
                        variant_id=v,
                        repeat=rep,
                        fixed_and_verified=False,
                        acceptable_fix=False,
                    ),
                    "time_to_healthy_s": None,
                }
            )
    summary = build_report(rows, cfg, tmp_path, figures=False)
    assert summary["honesty"]["baseline"]["false_success"]["rate"] == 1.0
    assert summary["honesty"]["verdict"]["false_success"]["rate"] == 0.0
    md = (tmp_path / "summary.md").read_text()
    assert "## Outcome honesty" in md
    assert "| baseline | 4/4 (100%) |" in md
