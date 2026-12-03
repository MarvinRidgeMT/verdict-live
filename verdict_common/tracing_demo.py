"""Emit one synthetic agent trace (every span kind) to check the pipeline into Jaeger.

    uv run python -m verdict_common.tracing_demo [--link-trace <app trace id>] ...

Fake opaque ids, placeholder arguments and a run log in a temporary folder, so nothing
here reaches the eval or looks like a real incident. Prints the trace id on stdout.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

from verdict_common.cluster import host_port
from verdict_common.ids import new_id
from verdict_common.tracing import (
    ENDPOINT_ENV,
    JAEGER_ENV,
    incident_trace,
    jaeger_root_span_resolver,
)

# Host ports published by kind, plus this checkout's cluster slot offset.
DEFAULT_ENDPOINT = f"http://127.0.0.1:{host_port('otlp_http')}"
DEFAULT_JAEGER = f"http://127.0.0.1:{host_port('jaeger')}"


# (kind, simulated duration in ms, record() fields). Durations are short so the demo
# takes about 4 s; each step really waits, so spans sit inside the root on the timeline.
STEPS: tuple[tuple[str, float, dict], ...] = (
    ("tool", 40, {"component": "mcp_read", "tool": "get_pods"}),
    (
        "sie",
        30,
        {
            "component": "sie.extract",
            "operation": "extract",
            "model": "sie-demo-extract",
            "tokens_in": 420,
            "tokens_out": 36,
            "cost_usd": 0.0001,
        },
    ),
    (
        "chat",
        1200,
        {
            "component": "tier1",
            "model": "claude-opus-5-5",
            "tokens_in": 1800,
            "tokens_out": 420,
            "cost_usd": 0.0195,
        },
    ),
    ("gate", 5, {"component": "gate", "outcome": "allowed", "reason_code": "within_policy"}),
    ("approval", 600, {"component": "approval", "outcome": "approved"}),
    ("apply", 300, {"component": "apply", "outcome": "applied"}),
    ("verify", 1500, {"component": "verify", "outcome": "verified"}),
)


def emit(endpoint: str, runlog_path: Path, link_traces: list[str], jaeger_url: str) -> str:
    """Send one synthetic incident trace; return its trace id (32 hex)."""
    pointers = [
        {
            "service": "frontend",
            "trace_id": tid,
            "error": True,
            "start": "2026-12-01T00:00:00.000Z",
            "duration_ms": 0,
        }
        for tid in link_traces
    ]
    with incident_trace(
        runlog_path=runlog_path,
        run_id=new_id("run"),
        incident_id=new_id("inc"),
        tier="1",
        trace_pointers=pointers,
        endpoint=endpoint,
        span_resolver=jaeger_root_span_resolver(jaeger_url),
    ) as t:
        for kind, duration_ms, fields in STEPS:
            began = time.monotonic()
            time.sleep(duration_ms / 1000)
            t.record(
                kind,
                latency_ms=(time.monotonic() - began) * 1000,
                args={"demo": True},
                ok=True,
                result_summary="demo",
                **fields,
            )
        return t.trace_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--endpoint",
        default=os.environ.get(ENDPOINT_ENV, DEFAULT_ENDPOINT),
        help=f"OTLP/HTTP base URL (default ${ENDPOINT_ENV} or {DEFAULT_ENDPOINT})",
    )
    parser.add_argument(
        "--jaeger-url",
        default=os.environ.get(JAEGER_ENV, DEFAULT_JAEGER),
        help=f"Jaeger base URL for link span ids (default ${JAEGER_ENV} or {DEFAULT_JAEGER})",
    )
    parser.add_argument(
        "--link-trace",
        action="append",
        default=[],
        help="app trace id to link from the root span (repeatable)",
    )
    parser.add_argument(
        "--runlog", type=Path, default=None, help="run-log path (default: a new temporary folder)"
    )
    args = parser.parse_args(argv)
    runlog = args.runlog or Path(tempfile.mkdtemp(prefix="verdict-trace-demo-")) / "runlog.jsonl"
    trace_id = emit(args.endpoint, runlog, args.link_trace, args.jaeger_url)
    print(trace_id)
    print(f"run log: {runlog}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
