import json
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from verdict_common.ids import new_id
from verdict_common.runlog import RunlogValidationError
from verdict_common.tracing import (
    SEMCONV_GENAI_VERSION,
    SERVICE_NAME,
    TracingValueError,
    incident_trace,
    links_from_trace_pointers,
)

APP_TRACE_32 = "4bf92f3577b34da6a3ce929d0e0e4736"
APP_TRACE_16 = "a3ce929d0e0e4736"

# Strings that must never reach a span. The fake key only has the shape of a secret.
PROMPT = "You are an SRE. Diagnose why cartservice keeps restarting."
LOG_LINE = "panic: runtime error: invalid memory address or nil pointer dereference"
SECRET = "-".join(["sk", "ant", "api03", "FAKE" * 8])  # no key-shaped literal for scanners
PLANTED = (PROMPT, LOG_LINE, SECRET, "nil pointer", "sk-ant-")


def _pointer(trace_id: str, service: str = "frontend") -> dict:
    return {
        "service": service,
        "trace_id": trace_id,
        "error": True,
        "start": "2026-12-01T10:00:00.000Z",
        "duration_ms": 12.5,
    }


@pytest.fixture
def ids() -> dict:
    return {"run_id": new_id("run"), "incident_id": new_id("inc")}


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


def _trace(tmp_path: Path, ids: dict, exporter: InMemorySpanExporter, **kw):
    return incident_trace(
        runlog_path=tmp_path / "runlog.jsonl",
        run_id=ids["run_id"],
        incident_id=ids["incident_id"],
        tier="1",
        exporter=exporter,
        **kw,
    )


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _by_name(spans: tuple[ReadableSpan, ...], name: str) -> ReadableSpan:
    matches = [s for s in spans if s.name == name]
    assert len(matches) == 1, [s.name for s in spans]
    return matches[0]


def _all_text(span: ReadableSpan) -> str:
    """Everything a span exports, flattened for grepping."""
    parts = [span.name, json.dumps(dict(span.attributes or {}), default=str)]
    parts += [e.name + json.dumps(dict(e.attributes or {}), default=str) for e in span.events]
    parts += [json.dumps(dict(link.attributes or {}), default=str) for link in span.links]
    parts.append(json.dumps(dict(span.resource.attributes), default=str))
    parts.append(span.status.description or "")
    return "\n".join(parts)


def _record_every_kind(t) -> None:
    t.record(
        "chat",
        component="tier1",
        model="claude-opus-5-5",
        tokens_in=1200,
        tokens_out=300,
        cost_usd=0.0435,
        latency_ms=2100.0,
        args={"prompt": PROMPT},
        ok=True,
        result_summary="3 causes",
    )
    t.record(
        "sie",
        component="sie.extract",
        operation="extract",
        model="sie-small-extract",
        tokens_in=500,
        tokens_out=40,
        cost_usd=0.0001,
        latency_ms=35.0,
        args={"log": LOG_LINE},
        ok=True,
        result_summary=LOG_LINE[:60],
    )
    t.record(
        "tool",
        component="mcp_read",
        tool="get_pod_logs",
        latency_ms=41.7,
        args={"pod": "cartservice-x", "token": SECRET},
        ok=True,
        result_summary=LOG_LINE,
    )
    t.record(
        "gate",
        component="gate",
        outcome="refused",
        reason_code="touches_secret",
        latency_ms=2.0,
        args={},
        ok=True,
        result_summary="refused",
    )
    t.record(
        "approval",
        component="approval",
        outcome="approved",
        latency_ms=15000.0,
        args={},
        ok=True,
        result_summary="approved",
    )
    t.record(
        "apply",
        component="apply",
        outcome="applied",
        latency_ms=800.0,
        args={},
        ok=True,
        result_summary="commit applied",
    )
    t.record(
        "verify",
        component="verify",
        outcome="failed",
        latency_ms=90000.0,
        args={},
        ok=False,
        result_summary="error rate still high",
    )


def test_pins_semconv_and_service_name():
    assert SEMCONV_GENAI_VERSION == "v0.1.0"
    assert SERVICE_NAME == "verdict-agent"


def test_root_span_follows_invoke_agent_convention(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    root = _by_name(exporter.get_finished_spans(), "invoke_agent verdict")
    assert root.kind == SpanKind.INTERNAL
    assert root.parent is None
    attrs = root.attributes
    assert attrs["gen_ai.operation.name"] == "invoke_agent"
    assert attrs["gen_ai.agent.name"] == "verdict"
    assert attrs["verdict.incident_id"] == ids["incident_id"]
    assert attrs["verdict.run_id"] == ids["run_id"]
    assert attrs["verdict.tier"] == "1"
    assert attrs["gen_ai.usage.input_tokens"] == 1700
    assert attrs["gen_ai.usage.output_tokens"] == 340
    assert attrs["verdict.cost_usd"] == pytest.approx(0.0436)
    assert root.resource.attributes["service.name"] == "verdict-agent"


def test_every_child_is_under_the_root_and_in_the_same_trace(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
        trace_id = t.trace_id
    spans = exporter.get_finished_spans()
    root = _by_name(spans, "invoke_agent verdict")
    children = [s for s in spans if s is not root]
    assert len(children) == 7
    assert all(s.parent.span_id == root.context.span_id for s in children)
    assert all(format(s.context.trace_id, "032x") == trace_id for s in spans)


def test_chat_span(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    span = _by_name(exporter.get_finished_spans(), "chat claude-opus-5-5")
    assert span.kind == SpanKind.CLIENT
    a = span.attributes
    assert a["gen_ai.operation.name"] == "chat"
    assert a["gen_ai.provider.name"] == "anthropic"
    assert a["gen_ai.request.model"] == "claude-opus-5-5"
    assert a["gen_ai.usage.input_tokens"] == 1200
    assert a["gen_ai.usage.output_tokens"] == 300
    assert a["verdict.cost_usd"] == pytest.approx(0.0435)
    assert a["gen_ai.agent.name"] == "verdict"
    # Span length matches the run-log latency.
    assert (span.end_time - span.start_time) == pytest.approx(2100.0 * 1e6, rel=1e-6)


def test_sie_span_named_by_task(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    span = _by_name(exporter.get_finished_spans(), "extract sie-small-extract")
    assert span.kind == SpanKind.CLIENT
    a = span.attributes
    assert a["gen_ai.operation.name"] == "extract"
    assert a["gen_ai.provider.name"] == "sie"
    assert a["gen_ai.request.model"] == "sie-small-extract"
    assert a["verdict.latency_ms"] == 35.0
    assert a["verdict.cost_usd"] == pytest.approx(0.0001)


def test_tool_span_carries_tool_name_and_evidence_id(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    span = _by_name(exporter.get_finished_spans(), "execute_tool get_pod_logs")
    line = next(x for x in _lines(tmp_path / "runlog.jsonl") if x["tool"] == "get_pod_logs")
    assert span.kind == SpanKind.INTERNAL
    assert span.attributes["gen_ai.operation.name"] == "execute_tool"
    assert span.attributes["gen_ai.tool.name"] == "get_pod_logs"
    assert span.attributes["verdict.evidence_id"] == line["evidence_id"]
    assert span.attributes["verdict.args_digest"] == line["args_digest"]


def test_gate_approval_apply_verify_spans(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    spans = exporter.get_finished_spans()
    gate = _by_name(spans, "gate")
    assert gate.attributes["verdict.gate.decision"] == "refused"
    assert gate.attributes["verdict.gate.reason_code"] == "touches_secret"
    assert _by_name(spans, "approval wait").attributes["verdict.approval.outcome"] == "approved"
    assert _by_name(spans, "apply").attributes["verdict.apply.outcome"] == "applied"
    verify = _by_name(spans, "verify wait")
    assert verify.attributes["verdict.verify.outcome"] == "failed"
    assert verify.status.status_code == StatusCode.ERROR
    assert verify.attributes["error.type"] == "_OTHER"


def test_runlog_line_matches_its_span(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        _record_every_kind(t)
    spans = {s.attributes.get("verdict.evidence_id"): s for s in exporter.get_finished_spans()}
    lines = _lines(tmp_path / "runlog.jsonl")
    assert len(lines) == 7
    for line in lines:
        span = spans[line["evidence_id"]]
        assert line["extra"]["span_id"] == format(span.context.span_id, "016x")
        assert line["extra"]["trace_id"] == format(span.context.trace_id, "032x")
        assert span.attributes["verdict.component"] == line["component"]
        assert span.attributes["verdict.ok"] == line["ok"]
        assert span.attributes.get("gen_ai.request.model") == line["model"]
        assert span.attributes.get("gen_ai.usage.input_tokens", 0) == line["tokens_in"]
        assert line["run_id"] == ids["run_id"] and line["incident_id"] == ids["incident_id"]
        assert line["tier"] == "1"


def test_caller_extra_is_kept(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        line = t.record(
            "tool",
            component="mcp_read",
            tool="get_pods",
            latency_ms=1.0,
            args={},
            ok=True,
            result_summary="ok",
            extra={"attempt": 2},
        )
    assert line["extra"]["attempt"] == 2 and "span_id" in line["extra"]


def test_spans_never_contain_prompt_log_or_secret(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter, trace_pointers=[_pointer(APP_TRACE_32)]) as t:
        _record_every_kind(t)
    for span in exporter.get_finished_spans():
        text = _all_text(span)
        for planted in PLANTED:
            assert planted not in text, f"{planted!r} leaked into span {span.name!r}"
        # result_summary is free text: it stays in the run log only.
        assert "result_summary" not in text and "3 causes" not in text


def test_free_text_outcome_rejected(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        for field, value in [
            ("outcome", "refused because the patch deletes the namespace"),
            ("reason_code", LOG_LINE),
        ]:
            with pytest.raises(TracingValueError):
                t.record(
                    "gate",
                    component="gate",
                    latency_ms=1.0,
                    args={},
                    ok=True,
                    result_summary="x",
                    **{field: value},
                )
        with pytest.raises(TracingValueError):
            t.record(
                "sie",
                component="sie.x",
                operation="summarize this log",
                model="m",
                latency_ms=1.0,
                args={},
                ok=True,
                result_summary="x",
            )
        with pytest.raises(TracingValueError):
            t.record(
                "chat", component="tier1", latency_ms=1.0, args={}, ok=True, result_summary="x"
            )  # chat needs a model
        with pytest.raises(TracingValueError):
            t.record(
                "tool", component="mcp_read", latency_ms=1.0, args={}, ok=True, result_summary="x"
            )  # tool needs a tool name
        with pytest.raises(TracingValueError):
            t.record(
                "nonsense", component="x", latency_ms=1.0, args={}, ok=True, result_summary="x"
            )
    assert not (tmp_path / "runlog.jsonl").exists()


def test_invalid_line_emits_no_span(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        with pytest.raises(RunlogValidationError):
            t.record(
                "tool",
                component="Not A Component",
                tool="get_pods",
                latency_ms=1.0,
                args={},
                ok=True,
                result_summary="x",
            )
    names = [s.name for s in exporter.get_finished_spans()]
    assert names == ["invoke_agent verdict"]
    assert not (tmp_path / "runlog.jsonl").exists()


def test_root_links_to_app_traces(tmp_path, ids, exporter):
    pointers = [_pointer(APP_TRACE_32), _pointer(APP_TRACE_16, "checkoutservice")]
    with _trace(tmp_path, ids, exporter, trace_pointers=pointers):
        pass
    root = _by_name(exporter.get_finished_spans(), "invoke_agent verdict")
    linked = [format(link.context.trace_id, "032x") for link in root.links]
    assert linked == [APP_TRACE_32, APP_TRACE_16.rjust(32, "0")]
    assert root.links[1].attributes["verdict.link.service"] == "checkoutservice"


def test_links_pad_64bit_trace_ids():
    (link,) = links_from_trace_pointers([_pointer(APP_TRACE_16)])
    assert link.context.trace_id == int(APP_TRACE_16, 16)


def test_bad_trace_pointers_are_skipped():
    bad = [
        {"trace_id": "zz"},
        {"service": "x"},
        "not a dict",
        _pointer("0" * 32),  # all-zero trace id is invalid in OTel
        {**_pointer(APP_TRACE_32), "service": LOG_LINE},  # free text service name
    ]
    assert links_from_trace_pointers(bad) == []
    assert links_from_trace_pointers(None) == []


def test_duplicate_trace_pointers_link_once():
    links = links_from_trace_pointers([_pointer(APP_TRACE_32), _pointer(APP_TRACE_32)])
    assert len(links) == 1


def test_record_writes_runlog_when_tracing_disabled(tmp_path, ids, monkeypatch):
    monkeypatch.delenv("VERDICT_OTLP_ENDPOINT", raising=False)
    with incident_trace(
        runlog_path=tmp_path / "runlog.jsonl",
        run_id=ids["run_id"],
        incident_id=ids["incident_id"],
        tier="0",
    ) as t:
        line = t.record(
            "tool",
            component="mcp_read",
            tool="get_pods",
            latency_ms=3.0,
            args={},
            ok=True,
            result_summary="12 pods",
        )
    assert _lines(tmp_path / "runlog.jsonl") == [line]
    assert t.enabled is False


def test_unreachable_endpoint_does_not_raise(tmp_path, ids):
    # Port 9 (discard) on localhost: nothing listens, so the export fails fast.
    with incident_trace(
        runlog_path=tmp_path / "runlog.jsonl",
        run_id=ids["run_id"],
        incident_id=ids["incident_id"],
        tier="0",
        endpoint="http://127.0.0.1:9",
        export_timeout_s=1.0,
    ) as t:
        t.record(
            "tool",
            component="mcp_read",
            tool="get_pods",
            latency_ms=3.0,
            args={},
            ok=True,
            result_summary="12 pods",
        )
    assert t.enabled is True
    assert len(_lines(tmp_path / "runlog.jsonl")) == 1


def test_root_marked_error_when_block_raises(tmp_path, ids, exporter):
    with pytest.raises(RuntimeError), _trace(tmp_path, ids, exporter):
        raise RuntimeError("agent crashed")
    root = _by_name(exporter.get_finished_spans(), "invoke_agent verdict")
    assert root.status.status_code == StatusCode.ERROR
    assert root.attributes["error.type"] == "RuntimeError"
    # The exception message is free text: it must not be exported.
    assert "agent crashed" not in _all_text(root)


def test_record_after_close_is_refused(tmp_path, ids, exporter):
    with _trace(tmp_path, ids, exporter) as t:
        pass
    with pytest.raises(RuntimeError):
        t.record(
            "tool",
            component="mcp_read",
            tool="get_pods",
            latency_ms=1.0,
            args={},
            ok=True,
            result_summary="x",
        )


def test_invalid_incident_or_tier_rejected(tmp_path, ids, exporter):
    with pytest.raises(TracingValueError):
        with incident_trace(
            runlog_path=tmp_path / "r.jsonl",
            run_id=ids["run_id"],
            incident_id="checkout-oom-train",
            tier="1",
            exporter=exporter,
        ):
            pass
    with pytest.raises(TracingValueError):
        with incident_trace(
            runlog_path=tmp_path / "r.jsonl",
            run_id=ids["run_id"],
            incident_id=ids["incident_id"],
            tier="2",
            exporter=exporter,
        ):
            pass
