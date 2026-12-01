"""Run-log lines and OpenTelemetry spans from one call, so the two never disagree.

    from verdict_common.tracing import incident_trace

    with incident_trace(runlog_path=run_dir / "runlog.jsonl", run_id=run_id,
                        incident_id=incident["incident_id"], tier="1",
                        trace_pointers=incident["trace_pointers"]) as t:
        t.record("chat", component="tier1", model="claude-opus-5-5", tokens_in=1200,
                 tokens_out=300, cost_usd=0.04, latency_ms=2100.0, args=request_args,
                 ok=True, result_summary="3 causes")
        t.record("tool", component="mcp_read", tool="get_pod_logs", latency_ms=41.7,
                 args=tool_args, ok=True, result_summary="120 lines", evidence_id=ev)
        t.record("gate", component="gate", outcome="refused", reason_code="touches_secret",
                 latency_ms=2.0, args={}, ok=True, result_summary="refused")

The run log is the source of truth: `record()` writes the line through
`verdict_common.runlog.append_runlog` first and only then finishes the span, built from
that same line (start = now - latency_ms). An invalid line raises and emits no span.

Spans carry ids, digests, numbers and short low-cardinality labels only. `args`,
`result_summary` and exception messages stay out of them: no prompts, log text or
secrets ever reach Jaeger.

Export: OTLP/HTTP to `$VERDICT_OTLP_ENDPOINT` (base URL, e.g. http://127.0.0.1:4318).
Unset means spans are dropped and only the run log is written. Export failures are
logged by the SDK and never raised into the agent.

Span names and attributes follow the OpenTelemetry GenAI semantic conventions
v0.1.0 (status Development), pinned below.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import requests
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Link, SpanContext, SpanKind, TraceFlags

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

# https://github.com/open-telemetry/semantic-conventions-genai/tree/v0.1.0/docs/gen-ai
# (released 2026-11-21; agent spans: gen-ai-agent-spans.md, Claude: anthropic.md,
# tools: execute-tool.md). error.type is from core semconv v1.45.0, which v0.1.0 links.
SEMCONV_GENAI_VERSION = "v0.1.0"
SERVICE_NAME = "verdict-agent"
AGENT_NAME = "verdict"
ENDPOINT_ENV = "VERDICT_OTLP_ENDPOINT"
JAEGER_ENV = "VERDICT_JAEGER_URL"  # e.g. http://127.0.0.1:16686; resolves link span ids
JAEGER_TIMEOUT_S = 2.0
MAX_LINKS = 10
TRACES_PATH = "/v1/traces"  # OTLP/HTTP signal path, as in the exporter's DEFAULT_TRACES_EXPORT_PATH
DEFAULT_EXPORT_TIMEOUT_S = 5.0
FLUSH_TIMEOUT_MS = 10_000
OTHER_ERROR = "_OTHER"  # error.type fallback value defined by semconv

StepKind = Literal["chat", "sie", "tool", "gate", "approval", "apply", "verify"]
STEP_KINDS: frozenset[str] = frozenset(StepKind.__args__)  # type: ignore[attr-defined]
GATE_DECISIONS = frozenset({"allowed", "refused"})
TIERS = frozenset({"0", "1", "baseline", "platform"})

# Short machine labels only: anything with spaces is free text and stays in the run log.
_LABEL = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")  # model and tool names
_ERROR_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$")
_INCIDENT_ID = re.compile(r"^inc-[0-9a-f]{12}$")
_RUN_ID = re.compile(r"^run-[0-9a-f]{12}$")
_TRACE_ID = re.compile(r"^[0-9a-f]{16,32}$")
_SPAN_ID = re.compile(r"^[0-9a-f]{16}$")

SpanResolver = Callable[[str], "str | None"]

_SPAN_NAMES = {
    "gate": "gate",
    "approval": "approval wait",
    "apply": "apply",
    "verify": "verify wait",
}


class TracingValueError(ValueError):
    """A value would put free text into a span, or a step is missing what its span needs."""


def _check(pattern: re.Pattern[str], value: Any, field: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise TracingValueError(f"{field} must match {pattern.pattern}, got {value!r}")
    return value


def jaeger_root_span_resolver(
    base_url: str, *, timeout_s: float = JAEGER_TIMEOUT_S
) -> SpanResolver:
    """trace id -> root span id (16 hex), read from Jaeger's /api/v3/traces/{id}.

    The root is the earliest span without a parent. Any error or a missing trace gives
    None: link resolution must never stop the agent.
    """
    base = base_url.rstrip("/")

    def resolve(trace_id: str) -> str | None:
        try:
            r = requests.get(f"{base}/api/v3/traces/{trace_id}", timeout=timeout_s)
            if not r.ok:
                return None
            spans = [
                s
                for rs in r.json()["result"]["resourceSpans"]
                for ss in rs["scopeSpans"]
                for s in ss["spans"]
            ]
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None
        roots = [s for s in spans if not s.get("parentSpanId")]
        if not roots:
            return None
        return min(roots, key=lambda s: int(s.get("startTimeUnixNano") or 0)).get("spanId")

    return resolve


def _span_id_for(
    pointer: Mapping[str, Any], trace_id: str, span_resolver: SpanResolver | None
) -> int | None:
    span_id = pointer.get("span_id")
    if span_id is None and span_resolver is not None:
        try:
            span_id = span_resolver(trace_id)
        except Exception:  # a resolver failure only costs the link
            return None
    if not (isinstance(span_id, str) and _SPAN_ID.fullmatch(span_id)):
        return None
    return int(span_id, 16) or None


def _linkable_trace_ids(pointers: Iterable[Any]) -> set[int]:
    """Distinct non-zero trace ids among well-formed pointers."""
    ids: set[int] = set()
    for p in pointers:
        if isinstance(p, Mapping) and isinstance(p.get("trace_id"), str):
            if _TRACE_ID.fullmatch(p["trace_id"]) and int(p["trace_id"], 16):
                ids.add(int(p["trace_id"], 16))
    return ids


def links_from_trace_pointers(
    pointers: Iterable[Any] | None, *, span_resolver: SpanResolver | None = None
) -> list[Link]:
    """One span link per distinct app trace in incident.json `trace_pointers`.

    A link needs the app span's id too: Jaeger's UI refuses to render a trace whose link
    has none. Pointers don't carry it today, so it comes from `span_resolver` (the app
    trace's root span, see `jaeger_root_span_resolver`); a pointer's own `span_id` wins.
    Pointers that are malformed or can't be resolved are skipped; at most MAX_LINKS.
    64-bit trace ids are left-padded to 128 bits.
    """
    links: list[Link] = []
    seen: set[int] = set()
    for p in pointers or ():
        if len(links) >= MAX_LINKS:
            break
        if not isinstance(p, Mapping):
            continue
        tid, service = p.get("trace_id"), p.get("service")
        if not (isinstance(tid, str) and _TRACE_ID.fullmatch(tid)):
            continue
        if not (isinstance(service, str) and _LABEL.fullmatch(service)):
            continue
        value = int(tid, 16)
        if value == 0 or value in seen:
            continue
        span_id = _span_id_for(p, tid, span_resolver)
        if span_id is None:
            continue
        seen.add(value)
        ctx = SpanContext(
            trace_id=value,
            span_id=span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        attrs = {"verdict.link.service": service, "verdict.link.error": p.get("error") is True}
        links.append(Link(ctx, attrs))
    return links


def _provider(
    exporter: SpanExporter | None, endpoint: str | None, export_timeout_s: float
) -> tuple[TracerProvider, bool]:
    resource = Resource.create({"service.name": SERVICE_NAME})
    provider = TracerProvider(resource=resource)
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        return provider, True
    if not endpoint:
        return provider, False
    # Imported here so the module loads (and the run log works) even without the exporter.
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    otlp = OTLPSpanExporter(endpoint=endpoint.rstrip("/") + TRACES_PATH, timeout=export_timeout_s)
    provider.add_span_processor(BatchSpanProcessor(otlp))
    return provider, True


class AgentTrace:
    """One incident's root span. Create it with `incident_trace()`."""

    def __init__(
        self,
        tracer: trace.Tracer,
        root: trace.Span,
        *,
        runlog_path: Path,
        run_id: str,
        incident_id: str,
        tier: str,
        enabled: bool,
    ) -> None:
        self._tracer = tracer
        self._root = root
        self._parent = trace.set_span_in_context(root)
        self._runlog_path = runlog_path
        self._ids = {"run_id": run_id, "incident_id": incident_id, "tier": tier}
        self._totals = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}
        self._closed = False
        self.enabled = enabled

    @property
    def trace_id(self) -> str:
        return format(self._root.get_span_context().trace_id, "032x")

    def record(
        self,
        kind: str,
        *,
        component: str,
        latency_ms: float,
        ok: bool,
        result_summary: str,
        args: Any,
        model: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        tool: str | None = None,
        evidence_id: str | None = None,
        operation: str | None = None,
        provider: str | None = None,
        outcome: str | None = None,
        reason_code: str | None = None,
        error_type: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one run-log line and the matching child span. Returns the line written."""
        if self._closed:
            raise RuntimeError("incident trace already closed")
        name, span_kind, attrs = _step_shape(
            kind,
            model=model,
            tool=tool,
            operation=operation,
            provider=provider,
            outcome=outcome,
            reason_code=reason_code,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )
        if error_type is not None:
            _check(_ERROR_TYPE, error_type, "error_type")
        if not (isinstance(latency_ms, int | float) and math.isfinite(latency_ms)):
            raise TracingValueError(f"latency_ms must be a finite number, got {latency_ms!r}")

        end_ns = time.time_ns()
        start_ns = end_ns - max(0, round(latency_ms * 1_000_000))
        span = self._tracer.start_span(
            name,
            context=self._parent,
            kind=span_kind,
            start_time=start_ns,
            record_exception=False,
            set_status_on_exception=False,
        )
        ctx = span.get_span_context()
        # The run log first: if the line is invalid this raises and the span is never
        # ended, so it is never exported.
        line = append_runlog(
            self._runlog_path,
            **self._ids,
            component=component,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            tool=tool,
            args_digest=args_digest(args),
            ok=ok,
            result_summary=result_summary,
            evidence_id=evidence_id or new_id("ev"),
            extra={
                **(extra or {}),
                "trace_id": format(ctx.trace_id, "032x"),
                "span_id": format(ctx.span_id, "016x"),
            },
        )
        span.set_attributes({**attrs, **_common_attrs(line)})
        if not ok:
            span.set_attribute("error.type", error_type or OTHER_ERROR)
            span.set_status(trace.StatusCode.ERROR)
        span.end(end_time=end_ns)
        self._totals["tokens_in"] += tokens_in
        self._totals["tokens_out"] += tokens_out
        self._totals["cost_usd"] += cost_usd
        return line

    def _close(self, exc: BaseException | None) -> None:
        self._closed = True
        self._root.set_attributes(
            {
                "gen_ai.usage.input_tokens": self._totals["tokens_in"],
                "gen_ai.usage.output_tokens": self._totals["tokens_out"],
                "verdict.cost_usd": self._totals["cost_usd"],
            }
        )
        if exc is not None:
            # The class name only: exception messages are free text.
            self._root.set_attribute("error.type", type(exc).__name__)
            self._root.set_status(trace.StatusCode.ERROR)
        self._root.end()


def _step_shape(
    kind: str,
    *,
    model: str | None,
    tool: str | None,
    operation: str | None,
    provider: str | None,
    outcome: str | None,
    reason_code: str | None,
    tokens_in: int,
    tokens_out: int,
) -> tuple[str, SpanKind, dict[str, Any]]:
    """Span name, kind and kind-specific attributes; raises before anything is written."""
    if kind not in STEP_KINDS:
        raise TracingValueError(f"kind must be one of {sorted(STEP_KINDS)}, got {kind!r}")
    if model is not None:
        _check(_NAME, model, "model")
    if tool is not None:
        _check(_NAME, tool, "tool")
    if kind in ("chat", "sie"):
        if model is None:
            raise TracingValueError(f"a {kind} step needs model")
        op = "chat" if kind == "chat" else _check(_LABEL, operation, "operation")
        prov = _check(_LABEL, provider or ("anthropic" if kind == "chat" else "sie"), "provider")
        return (
            f"{op} {model}",
            SpanKind.CLIENT,
            {
                "gen_ai.operation.name": op,
                "gen_ai.provider.name": prov,
                "gen_ai.request.model": model,
                "gen_ai.usage.input_tokens": tokens_in,
                "gen_ai.usage.output_tokens": tokens_out,
            },
        )
    if kind == "tool":
        if tool is None:
            raise TracingValueError("a tool step needs tool")
        return (
            f"execute_tool {tool}",
            SpanKind.INTERNAL,
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": tool,
            },
        )
    label = _check(_LABEL, outcome, "outcome")
    attrs: dict[str, Any] = {}
    if kind == "gate":
        if label not in GATE_DECISIONS:
            raise TracingValueError(f"gate outcome must be one of {sorted(GATE_DECISIONS)}")
        attrs["verdict.gate.decision"] = label
        if reason_code is not None:
            attrs["verdict.gate.reason_code"] = _check(_LABEL, reason_code, "reason_code")
    else:
        attrs[f"verdict.{kind}.outcome"] = label
    return _SPAN_NAMES[kind], SpanKind.INTERNAL, attrs


def _common_attrs(line: Mapping[str, Any]) -> dict[str, Any]:
    """Attributes every child span gets, copied from the validated run-log line."""
    return {
        "gen_ai.agent.name": AGENT_NAME,
        "verdict.run_id": line["run_id"],
        "verdict.incident_id": line["incident_id"],
        "verdict.tier": line["tier"],
        "verdict.component": line["component"],
        "verdict.evidence_id": line["evidence_id"],
        "verdict.args_digest": line["args_digest"],
        "verdict.ok": line["ok"],
        "verdict.latency_ms": float(line["latency_ms"]),
        "verdict.cost_usd": float(line["cost_usd"]),
    }


@contextmanager
def incident_trace(
    *,
    runlog_path: str | Path,
    run_id: str,
    incident_id: str,
    tier: str,
    trace_pointers: Iterable[Any] | None = (),
    exporter: SpanExporter | None = None,
    endpoint: str | None = None,
    export_timeout_s: float = DEFAULT_EXPORT_TIMEOUT_S,
    span_resolver: SpanResolver | None = None,
) -> Iterator[AgentTrace]:
    """Root span `invoke_agent verdict` for one incident, linked to its app traces.

    `exporter` (tests) wins over `endpoint`, which wins over $VERDICT_OTLP_ENDPOINT.
    Link span ids come from `span_resolver`, else from Jaeger at $VERDICT_JAEGER_URL
    (only while tracing is on). `verdict.links_unresolved` counts app traces left unlinked.
    Spans are flushed when the block exits; the root is marked ERROR if it raises.
    """
    _check(_RUN_ID, run_id, "run_id")
    _check(_INCIDENT_ID, incident_id, "incident_id")
    if tier not in TIERS:
        raise TracingValueError(f"tier must be one of {sorted(TIERS)}, got {tier!r}")
    provider, enabled = _provider(
        exporter, endpoint or os.environ.get(ENDPOINT_ENV), export_timeout_s
    )
    tracer = provider.get_tracer("verdict_common.tracing", schema_url=None)
    pointers = list(trace_pointers or ())
    jaeger_url = os.environ.get(JAEGER_ENV)
    if span_resolver is None and jaeger_url and enabled:
        span_resolver = jaeger_root_span_resolver(jaeger_url)
    links = links_from_trace_pointers(pointers, span_resolver=span_resolver)
    root = tracer.start_span(
        f"invoke_agent {AGENT_NAME}",
        kind=SpanKind.INTERNAL,
        context=trace.set_span_in_context(trace.INVALID_SPAN),  # always a new trace
        links=links,
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "verdict.incident_id": incident_id,
            "verdict.run_id": run_id,
            "verdict.tier": tier,
            "verdict.semconv_genai_version": SEMCONV_GENAI_VERSION,
            "verdict.links_unresolved": len(_linkable_trace_ids(pointers)) - len(links),
        },
        record_exception=False,
        set_status_on_exception=False,
    )
    agent_trace = AgentTrace(
        tracer,
        root,
        runlog_path=Path(runlog_path),
        run_id=run_id,
        incident_id=incident_id,
        tier=tier,
        enabled=enabled,
    )
    try:
        yield agent_trace
    except BaseException as exc:
        agent_trace._close(exc)
        raise
    else:
        agent_trace._close(None)
    finally:
        provider.force_flush(FLUSH_TIMEOUT_MS)
        provider.shutdown()
