"""Tier 1 test helpers (no cluster, no model)."""

from __future__ import annotations

import json
from pathlib import Path

from agent.tier1.llm_port import LlmResult

FIXTURES = Path(__file__).parent / "fixtures"
INCIDENT_ID = "inc-0123456789ab"
RUN_ID = "run-0123456789ab"
UPSTREAM = "NetworkPolicy/boutique/productcatalogservice"
AFTER = "2026-12-02T14:05:00Z"


def llm_result(payload=None, *, ok=True, text=None, cost=0.05, turns=3, error=None):
    return LlmResult(
        text=text if text is not None else json.dumps(payload),
        json=payload,
        model="claude-test",
        input_tokens=1000,
        output_tokens=200,
        cache_read_tokens=0,
        cache_write_tokens=0,
        latency_ms=1200.0,
        cost_usd_list_equiv=cost,
        num_turns=turns,
        session_id="s-1",
        ok=ok,
        error=error,
    )


def hypothesis(
    label="networkpolicy_blocks_dependency", target=UPSTREAM, sup=("ev-000000000001",), obs=None
):
    return {
        "cause_label": label,
        "target_resource": target,
        "supporting_evidence_ids": list(sup),
        "contradicting_evidence_ids": [],
        "predicted_observations": obs
        if obs is not None
        else [
            {
                "kind": "no_traffic",
                "from": "frontend",
                "to": "productcatalogservice",
                "after": AFTER,
            }
        ],
    }


def runlog_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]
