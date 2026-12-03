import json
from pathlib import Path

import jsonschema
import pytest
from itbench_fixtures import CART_POD, NS
from verdict_eval.itbench.adapter import (
    KNOWN_SCHEMA_GAPS,
    build_itbench_incident,
    snapshot_alerts,
    verdict_to_agent_output,
)
from verdict_eval.itbench.snapshot import Snapshot


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    return Snapshot.open(itbench_scenario, tmp_path / "cache")


@pytest.fixture
def built(snap):
    return build_itbench_incident(snap, "inc-0123456789ab")


def test_alerts_are_firing_deduplicated_without_watchdog(snap):
    alerts = snapshot_alerts(snap)
    assert [a["name"] for a in alerts] == ["RequestErrorRate"]
    assert alerts[0]["starts_at"] == "2026-03-12T21:35:00.000Z"
    assert alerts[0]["status"] == "firing"
    assert alerts[0]["labels"]["service_name"] == "frontend"


def test_incident_schema_gaps_are_only_known_ones(built):
    incident, gaps = built
    assert gaps, "an offline snapshot cannot claim to be the kind-verdict cluster"
    assert all(any(k in g for k in KNOWN_SCHEMA_GAPS) for g in gaps), gaps
    assert incident["cluster"]["context"] == "offline-snapshot"
    assert incident["recent_commits"] == []


def test_incident_content(built, snap):
    incident, _ = built
    assert incident["incident_id"] == "inc-0123456789ab"
    assert len(incident["alerts"]) == 1
    pods = {p["name"]: p for p in incident["pods"]}
    assert CART_POD in pods
    assert pods[CART_POD]["namespace"] == NS
    assert any(e["reason"] == "BackOff" for e in incident["events"])
    assert incident["window"]["end"].startswith("2026-03-12T21:39:00")


def test_incident_has_no_scenario_name(built):
    assert "Scenario-77" not in json.dumps(built[0])


REPO = Path(__file__).resolve().parents[3]


def test_contract_example_verdict_maps_targets_to_entities():
    """The real v1.0 contract example: cause_label + target (object_ref)."""
    verdict = json.loads((REPO / "contracts/examples/verdict.example.json").read_text())
    schema = json.loads((REPO / "contracts/verdict.schema.json").read_text())
    jsonschema.validate(verdict, schema)  # the fixture really is contract-shaped
    out = verdict_to_agent_output(verdict)
    # Two causes on the same target are one entity.
    assert [e["name"] for e in out["entities"]] == ["boutique/Deployment/cartservice"]
    assert all(e["contributing_factor"] is True for e in out["entities"])
    assert "memory_limit_too_low" in out["entities"][0]["reasoning"]
    assert out["unmapped"] == []


def test_cause_without_target_is_unmapped():
    out = verdict_to_agent_output(
        {
            "cause_set": [
                {"cause_label": "app.bug", "target": None, "score": 0.9, "evidence_ids": []}
            ]
        }
    )
    # Kept so the scorer counts it as a false positive, and listed as unmapped.
    assert [e["name"] for e in out["entities"]] == ["app.bug"]
    assert out["unmapped"] == ["app.bug"]


def test_verdict_without_cause_set():
    assert verdict_to_agent_output({}) == {"entities": [], "unmapped": []}


def test_merged_causes_keep_every_evidence_id():
    target = {"kind": "Deployment", "name": "cart", "namespace": "otel-demo"}
    out = verdict_to_agent_output(
        {
            "cause_set": [
                {"cause_label": "a", "target": target, "score": 0.6, "evidence_ids": ["ev-1"]},
                {
                    "cause_label": "b",
                    "target": target,
                    "score": 0.3,
                    "evidence_ids": ["ev-2", "ev-1"],
                },
            ]
        }
    )
    assert out["entities"][0]["evidence"] == "ev-1, ev-2"
