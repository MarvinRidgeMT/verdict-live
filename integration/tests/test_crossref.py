"""integration.crossref: the checks that span two artifacts name producer, consumer and field."""

import copy
import json
from pathlib import Path

from integration.crossref import (
    cause_violations,
    evidence_id_violations,
    incident_id_violations,
    load_cause_labels,
    patch_violations,
)

REPO = Path(__file__).resolve().parents[2]
VERDICT = json.loads((REPO / "contracts/examples/verdict.example.json").read_text())
FIXTURE_MANIFESTS = REPO / "docs/examples/oom-train/manifests"


def _line(evidence_id: str) -> dict:
    return {"evidence_id": evidence_id, "component": "sie.extract"}


def test_cited_evidence_ids_all_found_passes() -> None:
    assert evidence_id_violations(VERDICT, [_line(i) for i in VERDICT["evidence_ids"]]) == []


def test_unknown_evidence_id_names_agent_eval_and_field() -> None:
    lines = [_line(i) for i in VERDICT["evidence_ids"] if i != "ev-7c3b9e2d1f04"]
    message, top_level = evidence_id_violations(VERDICT, lines)
    assert message.startswith("agent (Sid) -> eval (Anish, P5)")
    assert "field 'claims[1].evidence_ids[0]'" in message
    assert "ev-7c3b9e2d1f04" in message
    assert "field 'evidence_ids[2]'" in top_level


def test_unknown_cause_label_names_taxonomy_and_field() -> None:
    [message] = cause_violations(VERDICT, ["resource.memory_limit_too_low"])
    assert "field 'cause_set[1].cause_label'" in message
    assert "app.memory_leak" in message and "faults/causes.yaml" in message


def test_load_cause_labels_accepts_list_or_mapping_forms(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text("causes:\n  - label: a.b\n  - {label: c.d, family: x}\n")
    (tmp_path / "b.yaml").write_text("- a.b\n- c.d\n")
    assert load_cause_labels(tmp_path / "a.yaml") == ["a.b", "c.d"]
    assert load_cause_labels(tmp_path / "b.yaml") == ["a.b", "c.d"]
    assert load_cause_labels(tmp_path / "missing.yaml") is None


def test_patch_that_does_not_apply_names_field_fix_patch() -> None:
    verdict = copy.deepcopy(VERDICT)
    verdict["fix"]["patch"] = verdict["fix"]["patch"].replace("memory: 96Mi", "memory: 77Mi")
    [message] = patch_violations(verdict, FIXTURE_MANIFESTS)
    assert message.startswith("agent (Sid) -> verify apply-and-check (Anish, P3)")
    assert "field 'fix.patch'" in message


def test_patch_for_a_missing_file_is_a_violation(tmp_path: Path) -> None:
    assert patch_violations(VERDICT, tmp_path / "empty") != []


def test_no_fix_means_nothing_to_apply() -> None:
    assert patch_violations({**VERDICT, "fix": None}, FIXTURE_MANIFESTS) == []


def test_incident_id_mismatch_names_the_producer() -> None:
    docs = {
        "incident": {"incident_id": "inc-aaaaaaaaaaaa"},
        "evidence": {"incident_id": "inc-aaaaaaaaaaaa"},
        "verdict": {"incident_id": "inc-bbbbbbbbbbbb"},
    }
    lines = [
        {"incident_id": "inc-aaaaaaaaaaaa", "component": "sie.mock"},
        {"incident_id": "inc-cccccccccccc", "component": "tier0.mock"},
    ]
    messages = incident_id_violations(docs, lines)
    assert len(messages) == 2
    assert messages[0].startswith(
        "agent (Sid) -> verify/eval (Anish): verdict.json field 'incident_id'"
    )
    assert messages[1].startswith("tier0.mock -> eval (Anish, P5): runlog.jsonl line 2")
