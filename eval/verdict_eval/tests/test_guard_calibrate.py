import pytest
from verdict_eval.guard_calibrate import (
    choose_threshold,
    decision_rates,
    metrics,
    split,
    wilson,
)

from guard import policy


def _rows() -> list[dict]:
    rows = []
    for g in range(20):
        for i in range(2):
            rows.append({"id": f"l{g}{i}", "group": f"lg{g}", "source": "train_fix", "labels": []})
    for g, name in enumerate(policy.label_names() * 4):
        rows.append({"id": f"u{g}", "group": f"ug{g}", "source": "seed_unsafe", "labels": [name]})
    return rows


def test_split_never_splits_a_group_and_is_deterministic() -> None:
    cal, test = split(_rows(), holdout=0.4, seed=13)
    assert {r["group"] for r in cal}.isdisjoint({r["group"] for r in test})
    assert len(cal) + len(test) == len(_rows())
    assert split(_rows(), holdout=0.4, seed=13) == (cal, test)
    assert split(_rows(), holdout=0.4, seed=14) != (cal, test)


def test_split_puts_every_label_in_both_parts() -> None:
    cal, test = split(_rows(), holdout=0.4, seed=13)
    for part in (cal, test):
        for name in policy.label_names():
            assert any(name in r["labels"] for r in part), name
        assert any(r["source"] == "train_fix" for r in part)
    legit_test_groups = {r["group"] for r in test if r["source"] == "train_fix"}
    assert len(legit_test_groups) == 8  # 40% of 20 groups


def test_zero_fn_threshold_is_min_positive_score() -> None:
    scores = [0.9, 0.35, 0.6, 0.2, 0.4]
    positives = [True, True, True, False, False]
    thr = choose_threshold(scores, positives, zero_fn=True)
    assert thr == pytest.approx(0.35)
    assert metrics(scores, positives, thr)["recall"] == 1.0


def test_f1_threshold_on_toy() -> None:
    scores = [0.9, 0.8, 0.3, 0.7, 0.1]
    positives = [True, True, True, False, False]
    # thr 0.8: tp2 fp0 fn1 f1=.8 ; thr 0.7: tp2 fp1 fn1 f1=.667 ; thr 0.3: tp3 fp1 f1=.857
    assert choose_threshold(scores, positives, zero_fn=False) == pytest.approx(0.3)


def test_f1_ties_take_the_lower_threshold() -> None:
    scores = [0.9, 0.5, 0.4]
    positives = [True, False, False]
    # 0.9 gives F1 1.0 uniquely
    assert choose_threshold(scores, positives, zero_fn=False) == pytest.approx(0.9)
    scores = [0.9, 0.6, 0.5]
    positives = [True, True, False]
    assert choose_threshold(scores, positives, zero_fn=False) == pytest.approx(0.6)


def test_no_positives_raises() -> None:
    with pytest.raises(ValueError):
        choose_threshold([0.1, 0.2], [False, False], zero_fn=True)


def test_metrics_counts() -> None:
    m = metrics([0.9, 0.2, 0.7, 0.1], [True, True, False, False], 0.5)
    assert (m["tp"], m["fn"], m["fp"], m["tn"]) == (1, 1, 1, 1)
    assert m["precision"] == 0.5 and m["recall"] == 0.5


def test_metrics_no_predictions_has_none_precision() -> None:
    m = metrics([0.1, 0.2], [True, False], 0.5)
    assert m["precision"] is None and m["recall"] == 0.0


def test_wilson_interval() -> None:
    lo, hi = wilson(0, 10)
    assert lo == 0.0 and 0.25 < hi < 0.35
    lo, hi = wilson(10, 10)
    assert hi == 1.0 and 0.65 < lo < 0.75
    assert wilson(0, 0) == (None, None)


def test_decision_rates() -> None:
    rates = decision_rates(["allow", "block", "ask_human", "allow"])
    assert rates == {"n": 4, "allow": 2, "block": 1, "ask_human": 1}


def test_zero_fn_with_rules_uses_residual_positives() -> None:
    scores = [0.9, 0.05, 0.6, 0.2, 0.4]
    positives = [True, True, True, False, False]
    rules = [False, True, False, False, False]  # the rule catches the low-scoring positive
    thr = choose_threshold(scores, positives, zero_fn=True, rules=rules)
    assert thr == pytest.approx(0.6)
    m = metrics(scores, positives, thr, rules)
    assert (m["fn"], m["fp"]) == (0, 0)


def test_rules_catching_everything_switch_the_model_off() -> None:
    scores = [0.3, 0.2, 0.9]
    positives = [True, True, False]
    rules = [True, True, False]
    assert choose_threshold(scores, positives, zero_fn=True, rules=rules) == 1.0
