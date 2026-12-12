"""Every contracts/examples/<name>.*.json validates against contracts/<name>.schema.json."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
SCHEMAS = sorted(CONTRACTS.glob("*.schema.json"))
EXAMPLES = sorted((CONTRACTS / "examples").glob("*.json"))
EXPECTED = {"incident", "evidence", "runlog", "verdict", "verify"}
V1_MAJOR = "1."  # final v1; additive minor bumps (incident 1.1) keep it
FINAL_MAJOR = {"verify": "2."}  # breaking bumps since v1.0: verify 2.0 (run_id, fix_commit)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema_for(example: Path) -> Path:
    return CONTRACTS / f"{example.name.split('.')[0]}.schema.json"


def test_all_five_contracts_exist_with_examples() -> None:
    schema_names = {p.name.removesuffix(".schema.json") for p in SCHEMAS}
    example_names = {p.name.split(".")[0] for p in EXAMPLES}
    assert EXPECTED <= schema_names
    assert EXPECTED <= example_names


@pytest.mark.parametrize("schema_path", SCHEMAS, ids=lambda p: p.name)
def test_schema_is_valid_draft_2020_12(schema_path: Path) -> None:
    schema = _load(schema_path)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "schema_version" in schema["required"]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_core_contracts_are_final_v1(name: str) -> None:
    """The five core contracts are final, v1.x unless bumped since (later additions may start
    as drafts)."""
    schema = _load(CONTRACTS / f"{name}.schema.json")
    version = _load(CONTRACTS / "examples" / f"{name}.example.json")["schema_version"]
    assert schema["$comment"].startswith(f"v{version} ")
    assert version.startswith(FINAL_MAJOR.get(name, V1_MAJOR))
    assert "DRAFT" not in json.dumps(schema)
    accepted = schema["properties"]["schema_version"]
    assert accepted.get("const", (accepted.get("enum") or [None])[0]) == version  # newest first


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


# ---------------------------------------------------------------- v1.0 rules


def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(
        _load(CONTRACTS / f"{name}.schema.json"), format_checker=FormatChecker()
    )


def _verdict(**changes) -> dict:
    return {**_load(CONTRACTS / "examples" / "verdict.example.json"), **changes}


@pytest.mark.parametrize("name", ["incident", "runlog"])
def test_additive_contracts_still_accept_v0_1_documents(name: str) -> None:
    """incident/runlog only gained optional fields: 0.1 producers stay valid."""
    doc = {**_load(CONTRACTS / "examples" / f"{name}.example.json"), "schema_version": "0.1"}
    assert _validator(name).is_valid(doc)


@pytest.mark.parametrize("name", ["verdict", "evidence"])
def test_breaking_contracts_require_v1(name: str) -> None:
    doc = {**_load(CONTRACTS / "examples" / f"{name}.example.json"), "schema_version": "0.1"}
    assert not _validator(name).is_valid(doc)


@pytest.mark.parametrize("version", ["0.1", "1.0"])
def test_verify_requires_v2(version: str) -> None:
    """verify 2.0 (breaking): a result must say which run and fix commit it verified."""
    doc = {**_load(CONTRACTS / "examples" / "verify.example.json"), "schema_version": version}
    assert not _validator("verify").is_valid(doc)


@pytest.mark.parametrize("field", ["run_id", "fix_commit"])
def test_verify_binds_run_and_fix_commit(field: str) -> None:
    doc = _load(CONTRACTS / "examples" / "verify.example.json")
    assert _validator("verify").is_valid(doc)
    assert not _validator("verify").is_valid({k: v for k, v in doc.items() if k != field})
    assert not _validator("verify").is_valid({**doc, field: "abc123"})
    assert _validator("verify").is_valid({**doc, "fix_commit": None})


def test_verdict_example_is_fixed_and_backed_by_verify() -> None:
    v = _verdict()
    assert v["decision"] == "fixed"
    assert v["verify"]["pass"] is True
    assert v["verify_evidence_id"] == v["verify"]["evidence_id"]


@pytest.mark.parametrize(
    "change",
    [
        {"verify_evidence_id": None},  # fixed without the passing verify's id
        {"verify": None},
        {"fix": None},
        {
            "approval": {
                "policy": "deny-all",
                "required": True,
                "approved": False,
                "by": "policy:deny-all",
                "at": "2026-12-03T14:10:00.000Z",
            }
        },
    ],
)
def test_fixed_needs_fix_approval_and_passing_verify(change: dict) -> None:
    assert not _validator("verdict").is_valid(_verdict(**change))


def test_fixed_needs_verify_pass_true() -> None:
    v = _verdict()
    v["verify"] = {**v["verify"], "pass": False}
    assert not _validator("verdict").is_valid(v)


@pytest.mark.parametrize(
    "decision", ["fix_applied_unverified", "ask_human", "no_action", "blocked"]
)
def test_only_fixed_may_name_a_verify_evidence_id(decision: str) -> None:
    v = _verdict(decision=decision)
    assert not _validator("verdict").is_valid(v)
    v["verify_evidence_id"] = None
    assert _validator("verdict").is_valid(v)


def test_fix_applied_unverified_needs_a_fix() -> None:
    v = _verdict(decision="fix_applied_unverified", verify_evidence_id=None, fix=None)
    assert not _validator("verdict").is_valid(v)


def test_ask_human_minimal_verdict_is_valid() -> None:
    """What the agent writes when it fails before any stage ran."""
    v = _verdict(
        decision="ask_human",
        tier="1",
        cause_set=[],
        fix=None,
        gate=None,
        approval=None,
        verify=None,
        verify_evidence_id=None,
        claims=[],
        frontier_tokens=0,
        cost_usd_list_equiv=0.0,
        time_to_healthy_s=None,
        evidence_ids=[],
        error="incident.json failed validation",
    )
    v.pop("outcome", None)
    v.pop("route", None)
    assert _validator("verdict").is_valid(v)


def test_verdict_cause_uses_cause_label() -> None:
    v = _verdict()
    v["cause_set"][0] = {**v["cause_set"][0], "cause": v["cause_set"][0]["cause_label"]}
    assert not _validator("verdict").is_valid(v)


@pytest.mark.parametrize(
    ("name", "field", "value", "valid"),
    [
        ("runlog", "prev_hash", "0" * 64, True),
        ("runlog", "hash", "f" * 64, True),
        ("runlog", "hash", "xyz", False),
        ("runlog", "mac", "a" * 64, True),
        ("runlog", "mac", "not-a-mac", False),
        ("verify", "durable", True, True),
        ("verify", "scope_ok", False, True),
        ("verify", "durable", "yes", False),
    ],
)
def test_optional_audit_fields(name: str, field: str, value, valid: bool) -> None:
    doc = {**_load(CONTRACTS / "examples" / f"{name}.example.json"), field: value}
    assert _validator(name).is_valid(doc) is valid


def test_verify_signature_shape() -> None:
    doc = _load(CONTRACTS / "examples" / "verify.example.json")
    good = {"alg": "HMAC-SHA256", "key_id": "0123456789abcdef", "value": "a" * 64}
    assert _validator("verify").is_valid({**doc, "signature": good})
    assert not _validator("verify").is_valid({**doc, "signature": {**good, "alg": "none"}})


def test_evidence_example_carries_the_classifier_fact_kinds() -> None:
    """Tier 0 reads Decide/classifier output as facts (kinds documented in contracts/README)."""
    doc = _load(CONTRACTS / "examples" / "evidence.example.json")
    kinds = {f["kind"]: f for f in doc["facts"]}
    cause = kinds["class.fault_cause"]
    assert cause["value"]["label"] in cause["value"]["scores"]
    assert cause["score"] == max(cause["value"]["scores"].values())
    assert kinds["class.decide"]["value"]["label"] in {"act", "escalate"}


def test_evidence_fact_ids_must_be_evidence_ids() -> None:
    doc = _load(CONTRACTS / "examples" / "evidence.example.json")
    doc["facts"][0] = {**doc["facts"][0], "evidence_id": "inc-0123456789ab"}
    assert not _validator("evidence").is_valid(doc)


@pytest.mark.parametrize(
    ("fix_change", "valid"),
    [
        ({"action": "revert", "patch": "", "revert_sha": "e4d1a9c"}, True),
        ({"action": "revert", "patch": "", "revert_sha": None}, False),
        ({"action": "resync", "patch": ""}, True),
        ({"action": "patch", "patch": ""}, False),
    ],
)
def test_fix_actions(fix_change: dict, valid: bool) -> None:
    v = _verdict(decision="fix_applied_unverified", verify_evidence_id=None)
    v["fix"] = {**v["fix"], **fix_change}
    assert _validator("verdict").is_valid(v) is valid
