from pathlib import Path

import pytest
from pydantic import ValidationError

from agent.tier1.model import (
    Hypothesis,
    InvestigationOutput,
    investigation_json_schema,
    parse_observation,
)
from agent.tier1.taxonomy import load_taxonomy, validate_labels

FIXTURES = Path(__file__).parent / "fixtures"

ALL_KINDS = [
    {
        "kind": "no_traffic",
        "from": "frontend",
        "to": "productcatalogservice",
        "after": "2026-12-02T14:00:00Z",
    },
    {
        "kind": "error_rate_above",
        "service": "frontend",
        "value": 0.05,
        "after": "2026-12-02T14:00:00Z",
    },
    {
        "kind": "latency_p95_above",
        "service": "frontend",
        "ms": 100,
        "after": "2026-12-02T14:00:00Z",
    },
    {"kind": "restarts_rising", "deployment": "cartservice"},
    {"kind": "endpoint_count", "service": "cartservice", "equals": 0},
    {"kind": "log_pattern", "service": "frontend", "template_id": "t-12"},
    {
        "kind": "object_field_equals",
        "object_kind": "Deployment",
        "name": "cartservice",
        "path": "spec.replicas",
        "value": "1",
    },
]


def _hyp(**over):
    base = {
        "cause_label": "networkpolicy_blocks_dependency",
        "target_resource": "NetworkPolicy/boutique/productcatalogservice",
        "supporting_evidence_ids": ["ev-0123456789ab"],
        "contradicting_evidence_ids": [],
        "predicted_observations": [ALL_KINDS[0]],
    }
    return {**base, **over}


@pytest.mark.parametrize("raw", ALL_KINDS, ids=lambda r: r["kind"])
def test_observation_kinds_roundtrip(raw):
    obs = parse_observation(raw)
    assert obs.model_dump(by_alias=True, mode="json") == raw


def test_observation_rejects_free_text():
    with pytest.raises(ValidationError):
        parse_observation({"kind": "note", "text": "frontend looks sad"})


def test_observation_rejects_extra_fields():
    with pytest.raises(ValidationError):
        parse_observation({**ALL_KINDS[3], "comment": "x"})


def test_hypothesis_rejects_bad_target():
    with pytest.raises(ValidationError):
        Hypothesis.model_validate(_hyp(target_resource="productcatalogservice"))


def test_hypothesis_rejects_bad_evidence_id():
    with pytest.raises(ValidationError):
        Hypothesis.model_validate(_hyp(supporting_evidence_ids=["see the logs"]))


def test_hypothesis_accepts_both_evidence_id_styles():
    h = Hypothesis.model_validate(_hyp(supporting_evidence_ids=["ev-0123456789ab", "ev_0041"]))
    assert h.supporting_evidence_ids == ("ev-0123456789ab", "ev_0041")


def test_investigation_output_needs_one_to_eight():
    with pytest.raises(ValidationError):
        InvestigationOutput.model_validate({"hypotheses": []})
    with pytest.raises(ValidationError):
        InvestigationOutput.model_validate({"hypotheses": [_hyp()] * 9})


def test_json_schema_is_self_contained():
    schema = investigation_json_schema()
    assert "$defs" not in str(schema) and "$ref" not in str(schema)
    assert schema["properties"]["hypotheses"]["maxItems"] == 8


def test_taxonomy_has_labels_and_descriptions_only():
    tax = load_taxonomy(FIXTURES / "causes.yaml")
    labels = {c.label for c in tax}
    assert "networkpolicy_blocks_dependency" in labels and "unknown" in labels
    assert all(c.description for c in tax)
    assert not hasattr(tax[0], "fix_class")


def test_validate_labels_reports_unknown_label():
    tax = load_taxonomy(FIXTURES / "causes.yaml")
    out = InvestigationOutput.model_validate({"hypotheses": [_hyp(cause_label="gremlins")]})
    assert validate_labels(out, tax) == ["unknown cause_label 'gremlins'"]


def test_taxonomy_snapshot_matches_the_real_file_when_present():
    from agent.tier1.taxonomy import DEFAULT_PATH, SNAPSHOT

    snap = load_taxonomy(SNAPSHOT)
    assert snap == load_taxonomy(FIXTURES / "causes.yaml")
    if DEFAULT_PATH.exists():
        assert snap == load_taxonomy(DEFAULT_PATH)
