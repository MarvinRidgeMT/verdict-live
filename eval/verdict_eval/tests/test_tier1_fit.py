import json
from pathlib import Path

import pytest
from verdict_eval.tier1_fit import (
    BEGIN,
    END,
    Example,
    FitResult,
    grid_search,
    load_examples,
    write_config,
)

from agent.tier1.settings import Weights, load_settings


def cand(label, target, service, sup=(), checks=()):
    return {
        "cause_label": label,
        "target": target,
        "service": service,
        "supporting": list(sup),
        "contradicting": [],
        "checks": list(checks),
        "decide_score": None,
        "source": "hypothesis",
    }


UP = ("networkpolicy_blocks_dependency", "NetworkPolicy/boutique/productcatalogservice")
SYM = ("wrong_env_value", "Deployment/boutique/frontend")


def search_input(n_evidence=4):
    """Symptom has more cited evidence; upstream has a confirmed prediction."""
    return {
        "alerting": ["frontend"],
        "n_evidence": n_evidence,
        "candidates": [
            cand(*SYM, "frontend", sup=["ev-000000000001", "ev-000000000002", "ev-000000000003"]),
            cand(*UP, "productcatalogservice", sup=["ev-000000000001"], checks=["true"]),
        ],
    }


def write_run(root: Path, run_id: str, doc: dict) -> Path:
    d = root / run_id
    d.mkdir(parents=True)
    (d / "tier1_search_input.json").write_text(json.dumps(doc))
    return d


def labels_file(root: Path, rows: dict) -> Path:
    p = root / "labels.json"
    p.write_text(json.dumps(rows))
    return p


def test_fit_prefers_weights_that_recover_the_true_cause(tmp_path):
    runs = [write_run(tmp_path, f"run-00000000000{i}", search_input()) for i in range(3)]
    labels = labels_file(tmp_path, {
        r.name: {"split": "train", "causes": [{"cause_label": UP[0], "target": UP[1]}]}
        for r in runs
    })  # fmt: skip
    examples = load_examples(runs, labels)
    result = grid_search(examples)
    assert isinstance(result, FitResult)
    assert result.top1_acc == 1.0 and result.n == 3
    assert result.weights.w4 > 0  # the confirmed prediction is what separates them


def test_refuses_runs_that_are_not_train(tmp_path):
    run = write_run(tmp_path, "run-000000000001", search_input())
    labels = labels_file(tmp_path, {run.name: {"split": "heldout", "causes": []}})
    with pytest.raises(ValueError, match="train"):
        load_examples([run], labels)


def test_refuses_runs_without_labels(tmp_path):
    run = write_run(tmp_path, "run-000000000001", search_input())
    with pytest.raises(ValueError, match="no label"):
        load_examples([run], labels_file(tmp_path, {}))


def test_writes_a_marked_block_and_keeps_the_rest(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("# comment kept\nmodel: x\nmax_turns: {tier1_investigate: 12}\n")
    fit = FitResult(Weights(w1=2.0, w2=0.5, w3=1.0, w4=2.0, w5=1.0, w6=0.25), 0.8, 1.1, 5)
    write_config(cfg, fit)
    write_config(cfg, fit)  # idempotent: one block
    text = cfg.read_text()
    assert text.startswith("# comment kept\n") and text.count(BEGIN) == 1 and END in text
    assert load_settings(cfg).weights == fit.weights


def test_example_type_is_exported():
    assert Example


def test_a_namesake_object_is_not_the_true_cause(tmp_path):
    """Codex #11: Deployment/x is not NetworkPolicy/x, even though both sit on service x."""
    doc = search_input()
    doc["candidates"][1]["target"] = "Deployment/boutique/productcatalogservice"
    run = write_run(tmp_path, "run-000000000009", doc)
    labels = labels_file(
        tmp_path,
        {run.name: {"split": "train", "causes": [{"cause_label": UP[0], "target": UP[1]}]}},
    )
    assert grid_search(load_examples([run], labels)).top1_acc == 0.0
