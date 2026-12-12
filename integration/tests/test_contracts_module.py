"""integration.contracts: artifacts validate; violations name producer, consumer, field."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from integration.contracts import CONTRACTS, runlog_violations, violations

REPO = Path(__file__).resolve().parents[2]


def _example(name: str) -> dict:
    for folder in (REPO / "contracts" / "examples", REPO / "integration" / "schemas" / "examples"):
        path = folder / f"{name}.example.json"
        if path.exists():
            return json.loads(path.read_text())
    raise FileNotFoundError(name)


@pytest.mark.parametrize("name", ["incident", "evidence", "verdict", "apply", "verify", "runlog"])
def test_every_contract_has_a_valid_schema_and_its_example_passes(name: str) -> None:
    schema = json.loads(CONTRACTS[name].schema_path.read_text())
    Draft202012Validator.check_schema(schema)
    # v1.x or later (verify is 2.0 since 2026-12-11); apply is a P3 draft
    assert schema["$comment"].startswith(("v1.", "v2.", "DRAFT v0.1"))
    assert violations(name, _example(name), f"{name}.json") == []


def test_contracts_dir_wins_over_drafts_when_both_exist() -> None:
    for name, info in CONTRACTS.items():
        official = REPO / "contracts" / f"{name}.schema.json"
        expected = official if official.exists() else REPO / "integration/schemas" / official.name
        assert info.schema_path == expected, name


def test_violation_names_producer_consumer_artifact_and_field() -> None:
    verdict = {**_example("verdict"), "tier": 0}
    messages = violations("verdict", verdict, "runs/run-x/verdict.json")
    assert messages  # type and enum both fail
    for message in messages:
        assert message.startswith("agent (Sid) -> verify/eval (Anish): runs/run-x/verdict.json")
        assert "field 'tier'" in message


def test_nested_field_path_uses_dots_and_indexes() -> None:
    verdict = _example("verdict")
    verdict["cause_set"][1]["cause_label"] = "Bad Label"
    [message] = violations("verdict", verdict, "verdict.json")
    assert "field 'cause_set[1].cause_label'" in message


def test_evidence_fact_without_evidence_id_is_reported_against_abhinav() -> None:
    evidence = _example("evidence")
    del evidence["facts"][0]["evidence_id"]
    [message] = violations("evidence", evidence, "evidence.json")
    assert message.startswith("evidence (Abhinav) -> agent (Sid)")
    assert "field 'facts[0]'" in message
    assert "evidence_id" in message


def test_runlog_violation_names_line_and_component(tmp_path: Path) -> None:
    good = _example("runlog")
    bad = {**good, "component": "sie.extract", "cost_usd": -1}
    path = tmp_path / "runlog.jsonl"
    path.write_text(json.dumps(good) + "\n" + json.dumps(bad) + "\n")
    [message] = runlog_violations(path)
    assert "line 2" in message
    assert message.startswith("sie.extract -> eval (Anish, P5)")
    assert "field 'cost_usd'" in message


def test_runlog_line_that_is_not_json_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    path.write_text("{not json\n")
    [message] = runlog_violations(path)
    assert "line 1" in message and "not valid JSON" in message
