import json
import shutil

import pytest

from evidence import __main__ as cli
from evidence import pipeline
from evidence.config import REPO_ROOT
from verdict_common.ids import new_id

EXAMPLE = REPO_ROOT / "docs" / "examples" / "oom-train" / "incident.json"


def _build(tmp_path, **kw):
    return pipeline.build(EXAMPLE, tmp_path / "run", run_id=new_id("run"), logs_mode="files", **kw)


def test_rules_only_output_is_valid_and_logged(tmp_path, evidence_validator):
    (tmp_path / "run").mkdir()
    doc = _build(tmp_path)
    assert not list(evidence_validator.iter_errors(doc))
    assert doc["sie"] == "off" and doc["producer"] == "evidence.rules"
    ids = [f["evidence_id"] for f in doc["facts"]]
    assert len(ids) == len(set(ids))
    lines = [json.loads(x) for x in (tmp_path / "run" / "runlog.jsonl").read_text().splitlines()]
    assert [ln["evidence_id"] for ln in lines if ln["component"] == "evidence"] == ids
    assert all(
        ln["component"].startswith("fallback.") for ln in lines if ln["evidence_id"] not in ids
    )


def test_oom_example_routes_to_tier0(tmp_path):
    (tmp_path / "run").mkdir()
    doc = _build(tmp_path)
    kinds = {f["kind"] for f in doc["facts"]}
    assert {
        "container.oom_killed",
        "log.first_error_line",
        "class.fault_cause",
        "class.decide",
    } <= kinds
    causes = [f for f in doc["facts"] if f["kind"] == "class.fault_cause"]
    assert causes[0]["subject"]["name"] == "cartservice"
    assert causes[0]["value"]["label"] == "memory_limit_too_low"
    assert causes[0]["value"]["evidence_ids"]  # cites the OOM fact
    dec = next(f for f in doc["facts"] if f["kind"] == "class.decide")
    assert dec["value"]["label"] == "act"
    assert doc["extra"]["runbook_hits"][0]["cause"] == "memory_limit_too_low"
    assert len(doc["extra"]["groups"]) == 1  # cartservice crash + frontend errors: one path


def test_sie_on_uses_models_and_stays_valid(tmp_path, fake_sie, evidence_validator):
    (tmp_path / "run").mkdir()
    doc = _build(tmp_path)
    assert not list(evidence_validator.iter_errors(doc))
    assert doc["sie"] == "on" and doc["producer"] == "sie.evidence"
    assert doc["extra"]["entity_source"] == "rules+sie"
    assert doc["extra"]["sie_cost_usd_est"] > 0
    assert doc["extra"]["runbook_hits"][0]["method"].startswith("hybrid")
    assert {"extract", "system_one", "encode", "score"} <= set(fake_sie.calls)
    lines = [json.loads(x) for x in (tmp_path / "run" / "runlog.jsonl").read_text().splitlines()]
    assert any(ln["component"].startswith("sie.") and ln["cost_usd"] > 0 for ln in lines)


def test_sie_failure_falls_back_per_step(tmp_path, fake_sie, evidence_validator):
    fake_sie.fail |= {"extract", "system_one"}
    (tmp_path / "run").mkdir()
    doc = _build(tmp_path)
    assert not list(evidence_validator.iter_errors(doc))
    assert doc["extra"]["entity_source"] == "rules"
    assert any("fell back" in n for n in doc["extra"]["notes"])
    assert doc["extra"]["decide"]["source"] == "rules"


def test_no_logs_still_works(tmp_path, evidence_validator):
    inc = tmp_path / "inc"
    inc.mkdir()
    shutil.copy(EXAMPLE, inc / "incident.json")
    doc = pipeline.build(inc / "incident.json", tmp_path, run_id=new_id("run"), logs_mode="none")
    assert not list(evidence_validator.iter_errors(doc))
    assert not any(f["kind"].startswith("log.") for f in doc["facts"])


def test_cli(tmp_path, capsys):
    assert (
        cli.main(["--incident", str(EXAMPLE), "--run-dir", str(tmp_path), "--logs", "files"]) == 0
    )
    assert json.loads((tmp_path / "evidence.json").read_text())["schema_version"] == "1.0"
    assert cli.main(["--incident", str(tmp_path / "missing.json"), "--run-dir", str(tmp_path)]) == 3


@pytest.mark.parametrize("word", ["ground_truth", "variant", "heldout", "held-out"])
def test_output_carries_no_answer_words(tmp_path, word):
    (tmp_path / "run").mkdir()
    assert word not in json.dumps(_build(tmp_path)).lower()
