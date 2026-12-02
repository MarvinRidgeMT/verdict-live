"""Live: the agent's spans reach Jaeger through the collector, linked to an app trace.

Needs OTLP/HTTP on the host (published by kind, or `make otlp-forward`) and the Jaeger
UI port. Override with VERDICT_OTLP_ENDPOINT / VERDICT_JAEGER_URL.
"""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests

from verdict_common.tracing import jaeger_root_span_resolver
from verdict_common.tracing_demo import emit

JAEGER = os.environ.get("VERDICT_JAEGER_URL", "http://127.0.0.1:16686")
OTLP = os.environ.get("VERDICT_OTLP_ENDPOINT", "http://127.0.0.1:4318")
EXPECTED = {
    "invoke_agent verdict",
    "execute_tool get_pods",
    "extract sie-demo-extract",
    "chat claude-opus-5-5",
    "gate",
    "approval wait",
    "apply",
    "verify wait",
}
FORBIDDEN = ("result_summary", 'demo"', "sk-ant-", "prompt")


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _recent_frontend_trace() -> str:
    now = datetime.now(UTC)
    r = requests.get(
        f"{JAEGER}/api/v3/traces",
        timeout=10,
        params={
            "query.service_name": "frontend",
            "query.start_time_min": _iso(now - timedelta(minutes=15)),
            "query.start_time_max": _iso(now),
            "query.num_traces": 1,
        },
    )
    r.raise_for_status()
    span = r.json()["result"]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    return span["traceId"]


def _spans(trace_id: str) -> tuple[list[dict], list[str]]:
    for _ in range(30):  # the collector batches; give it a few seconds
        r = requests.get(f"{JAEGER}/api/v3/traces/{trace_id}", timeout=10)
        if r.ok and r.json().get("result"):
            res = r.json()["result"]["resourceSpans"]
            spans = [s for rs in res for ss in rs["scopeSpans"] for s in ss["spans"]]
            if len(spans) >= len(EXPECTED):
                services = [
                    a["value"]["stringValue"]
                    for rs in res
                    for a in rs["resource"]["attributes"]
                    if a["key"] == "service.name"
                ]
                return spans, services
        time.sleep(1)
    pytest.fail(f"agent trace {trace_id} not in Jaeger after 30 s")


@pytest.mark.live
def test_agent_trace_reaches_jaeger_with_links(kind_cluster, tmp_path: Path) -> None:
    app_trace = _recent_frontend_trace()
    app_root = jaeger_root_span_resolver(JAEGER)(app_trace)
    assert app_root, "no root span found for the app trace"
    trace_id = emit(OTLP, tmp_path / "runlog.jsonl", [app_trace], JAEGER)
    spans, services = _spans(trace_id)

    assert set(services) == {"verdict-agent"}
    assert {s["name"] for s in spans} == EXPECTED
    root = next(s for s in spans if s["name"] == "invoke_agent verdict")
    # Jaeger's UI only renders links that name a span, so the link must carry the app root.
    assert [(lk["traceId"], lk["spanId"]) for lk in root.get("links", [])] == [
        (app_trace, app_root)
    ]
    children = [s for s in spans if s is not root]
    assert all(s["parentSpanId"] == root["spanId"] for s in children)
    assert all(root["startTimeUnixNano"] <= s["startTimeUnixNano"] for s in children)
    text = json.dumps(spans)
    for forbidden in FORBIDDEN:
        assert forbidden not in text
