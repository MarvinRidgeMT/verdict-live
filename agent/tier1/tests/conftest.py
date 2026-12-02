"""Shared Tier 1 fixtures: a context built from the pinned graph and the fixture taxonomy."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.runlog import RunLogger
from agent.stop_rules.gatelog import GateLog
from agent.tier1.depgraph import DepGraph
from agent.tier1.evidence_facts import EvidenceFact
from agent.tier1.investigate import Tier1Context
from agent.tier1.settings import Tier1Settings
from agent.tier1.taxonomy import load_taxonomy
from agent.tier1.tests.factories import AFTER, FIXTURES, INCIDENT_ID, RUN_ID


@pytest.fixture
def runlog(tmp_path) -> Path:
    return tmp_path / "runlog.jsonl"


@pytest.fixture
def ctx(runlog) -> Tier1Context:
    facts = [
        EvidenceFact(
            "ev-000000000001", "alert HighErrorRate firing: frontend 31% errors", "frontend"
        ),
        EvidenceFact(
            "ev-000000000002",
            "alert HighErrorRate firing: recommendationservice",
            "recommendationservice",
        ),
        EvidenceFact(
            "ev-000000000003", "commit abc: restrict ingress to productcatalogservice", None
        ),
    ]
    return Tier1Context(
        incident_id=INCIDENT_ID,
        run_id=RUN_ID,
        incident={"window": {"start": AFTER, "end": "2026-12-02T14:10:00Z"}, "alerts": []},
        facts=tuple(facts),
        alerting=frozenset({"frontend", "recommendationservice"}),
        taxonomy=load_taxonomy(FIXTURES / "causes.yaml"),
        graph=DepGraph.load_pinned(),
        settings=Tier1Settings(),
        gatelog=GateLog(runlog, RUN_ID, INCIDENT_ID),
        run_log=RunLogger(runlog, RUN_ID, INCIDENT_ID),
        mcp_config=None,
    )
