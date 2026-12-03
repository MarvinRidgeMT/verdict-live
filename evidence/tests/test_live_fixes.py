"""Fixes from the first live run on docs/examples/oom-train (docs/evidence/live-check.md)."""

import pytest

from evidence import decide, pipeline, sie
from evidence.config import REPO_ROOT
from verdict_common.ids import new_id

EXAMPLE = REPO_ROOT / "docs" / "examples" / "oom-train" / "incident.json"
K = "memory_limit_too_low@Deployment/boutique/cartservice"
QS = {"q": {"type": "noul", "instructions": "Is it?"}}
# 8 lines of 36 chars: 295 chars; whole lines up to half of that are 4 lines, 147 chars.
LONG_STATE = "\n".join(f"- fact number {i} " + "x" * 20 for i in range(8))


def _build(tmp_path):
    (tmp_path / "run").mkdir(exist_ok=True)
    return pipeline.build(EXAMPLE, tmp_path / "run", run_id=new_id("run"), logs_mode="files")


# --- decide: the state must fit GLiNER2.5-Decide's 512-token window -------------------------


def test_input_too_long_is_its_own_error(fake_sie):
    fake_sie.max_state = 5
    with pytest.raises(sie.SieInputTooLong):
        sie.decide("decide", "x" * 50, QS)
    assert issubclass(sie.SieInputTooLong, sie.SieUnavailable)  # old callers still fall back


def test_state_text_is_short_and_has_no_repeats(tmp_path):
    doc = _build(tmp_path)  # rules only
    state = decide.state_text(doc["facts"], doc["extra"]["templates"])
    lines = state.splitlines()
    assert len(state) <= decide.STATE_CHARS
    assert len(lines) == len(set(lines))
    assert "OOMKilled" in lines[0]  # strongest facts first
    assert sum("OutOfMemoryException" in ln for ln in lines) == 1  # template == first error line
    assert not any(ln.startswith("- cartservice: exception_type=") for ln in lines)  # derived


def test_decide_retries_once_with_a_shorter_state(fake_sie):
    fake_sie.max_state = 150
    d = decide.decide({K: 0.95}, LONG_STATE, use_sie=True)
    assert d["source"] == "rules+sie" and d["answers"] and d["fallback"] is None
    assert len(fake_sie.states) == 2
    assert len(fake_sie.states[1]) <= 150 < len(fake_sie.states[0])
    assert fake_sie.states[1].splitlines() == LONG_STATE.splitlines()[:4]  # whole lines kept


def test_decide_still_too_long_falls_back_and_says_why(fake_sie):
    fake_sie.max_state = 10
    d = decide.decide({K: 0.95}, LONG_STATE, use_sie=True)
    assert d["label"] == "act" and d["source"] == "rules" and d["answers"] == {}
    assert "does not fit" in d["fallback"]
    assert len(fake_sie.states) == 2  # one retry, no more


def test_pipeline_decide_answers_within_budget(tmp_path, fake_sie):
    fake_sie.max_state = decide.STATE_CHARS
    doc = _build(tmp_path)
    assert doc["extra"]["decide"]["source"] == "rules+sie"
    assert len(fake_sie.states) == 1  # fits first time, no retry


def test_pipeline_puts_the_decide_fallback_in_notes(tmp_path, fake_sie):
    fake_sie.fail.add("system_one")
    doc = _build(tmp_path)
    assert doc["extra"]["decide"]["source"] == "rules"
    assert any(n.startswith("decide fell back to rules") for n in doc["extra"]["notes"])


# --- extract: SIE adds entities, never removes the rule ones ---------------------------------


def _entities(doc, service):
    return [
        e
        for f in doc["facts"]
        if f["kind"] == "log.entities" and f["subject"]["name"].startswith(service)
        for e in f["value"]["entities"]
    ]


def test_sie_entities_are_merged_with_rule_entities(tmp_path, fake_sie):
    doc = _build(tmp_path)
    assert doc["extra"]["entity_source"] == "rules+sie"
    front = {(e["label"], e["text"]): e["source"] for e in _entities(doc, "frontend")}
    assert front[("grpc_code", "Unavailable")] == "rules"  # SIE did not return it: kept
    assert ("error_message", "connection refused") in front  # natural label mapped back
    for svc in ("frontend", "cartservice"):
        pairs = [(e["label"], e["text"].lower()) for e in _entities(doc, svc)]
        assert len(pairs) == len(set(pairs))


def test_sie_extract_is_sent_natural_language_labels(tmp_path, fake_sie):
    _build(tmp_path)
    sent = [
        kw["labels"] for kw in fake_sie.kwargs if kw["labels"] and "error message" in kw["labels"]
    ]
    assert sent and all("_" not in lb for lb in sent[0])


def test_extract_failure_keeps_rule_entities(tmp_path, fake_sie):
    fake_sie.fail.add("extract")
    doc = _build(tmp_path)
    assert doc["extra"]["entity_source"] == "rules"
    assert ("grpc_code", "Unavailable") in {
        (e["label"], e["text"]) for e in _entities(doc, "frontend")
    }
