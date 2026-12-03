"""Run-log lines as the eval scores them (docs/eval/sut-contract.md, request "SIE run-log lines").

The eval counts every `sie.*` line as one SIE call, flags any `sie.*` line with SIE off, and
prices every other line that names a model as a frontier call. These tests run the eval's own
reader (verdict_eval.score.runlog_cost) and the agent's own Tier 0 reader over our output.
"""

import json
from collections import Counter

import pytest
import yaml
from verdict_eval.score import runlog_cost

from agent.tier0.facts import decide_score
from evidence import pipeline
from evidence.config import REPO_ROOT
from verdict_common.ids import new_id

EXAMPLE = REPO_ROOT / "docs" / "examples" / "oom-train" / "incident.json"
EVAL_CFG = yaml.safe_load((REPO_ROOT / "eval/verdict_eval/config.yaml").read_text())
CART = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
# Stages that call SIE on this incident (memory has no index here, so it calls nothing).
STAGES = {"extract", "decide", "classify", "rerank", "group"}


def _run(tmp_path, **kw):
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    doc = pipeline.build(EXAMPLE, run, run_id=new_id("run"), logs_mode="files", **kw)
    path = run / "runlog.jsonl"
    lines = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return doc, lines


def _fallbacks(lines):
    return Counter(ln["component"] for ln in lines if ln["component"].startswith("fallback."))


def test_sie_off_logs_fallbacks_and_no_sie_lines(tmp_path):
    doc, lines = _run(tmp_path)
    assert not [ln for ln in lines if ln["component"].startswith("sie.")]
    assert _fallbacks(lines) == Counter(f"fallback.{s}" for s in STAGES)
    for ln in lines:
        if ln["component"].startswith("fallback."):
            assert ln["model"] is None and ln["cost_usd"] == 0 and ln["result_summary"]
    cost = runlog_cost(EVAL_CFG, lines)  # raises on a model it can't price
    assert cost["sie_calls"] == 0 and cost["frontier_cost_usd"] == 0
    assert doc["sie"] == "off"


def test_fact_lines_are_not_model_calls(tmp_path, fake_sie):
    doc, lines = _run(tmp_path)
    facts = [ln for ln in lines if ln["component"] == "evidence"]
    assert [ln["evidence_id"] for ln in facts] == [f["evidence_id"] for f in doc["facts"]]
    assert all(ln["model"] is None and ln["cost_usd"] == 0 for ln in facts)


def test_sie_on_counts_exactly_the_real_calls(tmp_path, fake_sie):
    _, lines = _run(tmp_path)
    assert not _fallbacks(lines)
    sie_lines = [ln for ln in lines if ln["component"].startswith("sie.")]
    assert len(sie_lines) == len(fake_sie.calls)  # one per uncached client call, no fact lines
    assert all(ln["cost_usd"] is not None and ln["model"] for ln in sie_lines)
    cost = runlog_cost(EVAL_CFG, lines)
    assert cost["sie_calls"] == len(fake_sie.calls) and cost["sie_cost_usd"] > 0
    assert cost["frontier_cost_usd"] == 0


def test_refused_decide_logs_one_fallback(tmp_path, fake_sie):
    fake_sie.max_state = 10  # every state is too long, retry included
    doc, lines = _run(tmp_path)
    assert _fallbacks(lines) == Counter({"fallback.decide": 1})
    (line,) = [ln for ln in lines if ln["component"] == "fallback.decide"]
    assert "does not fit" in line["result_summary"]
    assert doc["extra"]["decide"]["source"] == "rules"


def test_job_turned_off_logs_its_fallback(tmp_path, fake_sie, monkeypatch):
    monkeypatch.setenv("VERDICT_SIE_OFF", "rerank")
    _, lines = _run(tmp_path)
    assert _fallbacks(lines) == Counter({"fallback.rerank": 1})


def test_embedding_failure_logs_search_and_group_fallbacks(tmp_path, fake_sie):
    fake_sie.fail.add("encode")
    _, lines = _run(tmp_path)
    assert _fallbacks(lines) == Counter({"fallback.rerank": 1, "fallback.group": 1})


def test_no_runlog_writes_no_lines(tmp_path, fake_sie):
    fake_sie.fail.add("encode")
    _run(tmp_path, write_runlog=False)
    assert not (tmp_path / "run" / "runlog.jsonl").exists()


# --- class.decide as Tier 0 routing reads it (contract v1.0, requests S0) --------------------


def _decide_fact(doc):
    return next(f for f in doc["facts"] if f["kind"] == "class.decide")


def test_decide_fact_names_the_target_and_scores_the_label(tmp_path):
    doc, _ = _run(tmp_path)
    fact = _decide_fact(doc)
    assert fact["subject"] == CART
    assert fact["value"]["label"] == "act"
    assert fact["score"] == pytest.approx(doc["extra"]["cause_scores"][_top(doc)])
    assert decide_score(doc, CART) == ("act", fact["score"], fact["evidence_id"])


def test_vetoed_decide_scores_the_veto(tmp_path, fake_sie):
    fake_sie.noul = 0.9  # yes to every question: q_multiple, q_noise, q_dependency veto
    doc, _ = _run(tmp_path)
    fact = _decide_fact(doc)
    assert fact["value"]["label"] == "escalate" and fact["score"] == pytest.approx(0.9)
    assert decide_score(doc, CART)[0] == "escalate"


def _top(doc):
    return max(doc["extra"]["cause_scores"].items(), key=lambda kv: kv[1])[0]
