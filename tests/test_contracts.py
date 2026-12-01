"""Every contracts/examples/<name>.*.json validates against contracts/<name>.schema.json."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
SCHEMAS = sorted(CONTRACTS.glob("*.schema.json"))
EXAMPLES = sorted((CONTRACTS / "examples").glob("*.json"))
EXPECTED = {"incident", "runlog", "verdict", "verify"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema_for(example: Path) -> Path:
    return CONTRACTS / f"{example.name.split('.')[0]}.schema.json"


def test_all_four_contracts_exist_with_examples() -> None:
    schema_names = {p.name.removesuffix(".schema.json") for p in SCHEMAS}
    example_names = {p.name.split(".")[0] for p in EXAMPLES}
    assert EXPECTED <= schema_names
    assert EXPECTED <= example_names


@pytest.mark.parametrize("schema_path", SCHEMAS, ids=lambda p: p.name)
def test_schema_is_valid_draft_2020_12_and_marked_draft(schema_path: Path) -> None:
    schema = _load(schema_path)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$comment"].startswith("DRAFT v0.1")
    assert "schema_version" in schema["required"]


@pytest.mark.parametrize("example_path", EXAMPLES, ids=lambda p: p.name)
def test_example_validates_against_its_schema(example_path: Path) -> None:
    schema_path = _schema_for(example_path)
    assert schema_path.exists(), f"no schema for {example_path.name}"
    validator = Draft202012Validator(_load(schema_path), format_checker=FormatChecker())
    errors = [e.message for e in validator.iter_errors(_load(example_path))]
    assert errors == []


def test_incident_rejects_log_text_field() -> None:
    validator = Draft202012Validator(_load(CONTRACTS / "incident.schema.json"))
    example = _load(CONTRACTS / "examples" / "incident.example.json")
    pointer_with_text = {**example["log_pointers"][0], "text": "raw log lines"}
    bad = {**example, "log_pointers": [pointer_with_text]}
    assert not validator.is_valid(bad)


def test_format_checker_actually_checks_date_time() -> None:
    # FormatChecker silently skips date-time unless rfc3339-validator is installed.
    validator = Draft202012Validator({"format": "date-time"}, format_checker=FormatChecker())
    assert validator.is_valid("2026-12-03T14:07:22.418Z")
    assert not validator.is_valid("not-a-date")
    assert not validator.is_valid("2026-99-99T99:99:99Z")


def _verify_with(passed: bool, check_results: list[bool]) -> dict:
    example = _load(CONTRACTS / "examples" / "verify.example.json")
    check = example["checks"][0]
    return {**example, "pass": passed, "checks": [{**check, "pass": p} for p in check_results]}


@pytest.mark.parametrize(
    ("passed", "check_results", "valid"),
    [
        (True, [True, True], True),
        (False, [True, False], True),
        (True, [True, False], False),
        (False, [True, True], False),
    ],
)
def test_verify_pass_must_agree_with_checks(
    passed: bool, check_results: list[bool], valid: bool
) -> None:
    validator = Draft202012Validator(_load(CONTRACTS / "verify.schema.json"))
    assert validator.is_valid(_verify_with(passed, check_results)) is valid


@pytest.mark.parametrize(
    ("schema", "path", "wrong_id"),
    [
        ("incident", ["incident_id"], "run-0123456789ab"),
        ("verify", ["incident_id"], "ev-0123456789ab"),
        ("verdict", ["incident_id"], "ev-0123456789ab"),
        ("verdict", ["claims", 0, "evidence_ids", 0], "inc-0123456789ab"),
        ("runlog", ["evidence_id"], "run-0123456789ab"),
    ],
)
def test_ids_must_carry_the_prefix_for_their_field(schema: str, path: list, wrong_id: str) -> None:
    document = _load(CONTRACTS / "examples" / f"{schema}.example.json")
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = wrong_id
    assert not Draft202012Validator(_load(CONTRACTS / f"{schema}.schema.json")).is_valid(document)
