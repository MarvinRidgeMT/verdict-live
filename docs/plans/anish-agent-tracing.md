# Agent self-tracing (ADD-12, agent-independent part) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A shared helper that writes each run-log line and the matching OpenTelemetry span in one call, plus OTLP reachable from the host, so Sid's agent can show up in Jaeger as service `verdict-agent` next to the app traces.

**Architecture:** `verdict_common/tracing.py` owns a private `TracerProvider` (resource `service.name=verdict-agent`) and an `AgentTrace` object. `AgentTrace.record(...)` validates and appends the run-log line through `append_runlog`, then builds the span **from that written line** (start = now − `latency_ms`), so span and line cannot disagree. Spans only carry typed, low-cardinality fields and ids; free text (`result_summary`, arguments, prompts) never reaches them. The collector gets a NodePort Service for OTLP and kind maps it to the host on the next cluster create; on the running cluster a `port-forward` is the stopgap.

**Tech Stack:** Python 3.12, `opentelemetry-sdk==1.45.2`, `opentelemetry-exporter-otlp-proto-http==1.45.2` (1.45.3 was published the day of writing, so skipped), OTLP/HTTP to the collector's 4318.

**Spec:** `12-agent-self-tracing.md` (ADD-12, owner Sid). Scope agreed with Anish on 2026-12-01: build the helper and the OTLP exposure now; Sid wires it into the agent after the Dec 4 gate. The Jaeger screenshot of a **live train incident** waits for the agent.

## Global Constraints

- GenAI semantic conventions pinned to **`semantic-conventions-genai` v0.1.0** (released 2026-11-21, status Development): https://github.com/open-telemetry/semantic-conventions-genai/tree/v0.1.0/docs/gen-ai. `error.type` comes from core semconv v1.45.0, which that release links.
- Root span: name `invoke_agent verdict`, kind INTERNAL, `gen_ai.operation.name=invoke_agent`, `gen_ai.agent.name=verdict`, opaque incident id, tier (agent-spans.md "Invoke agent internal span").
- Claude call: name `chat {model}`, kind CLIENT, `gen_ai.operation.name=chat`, `gen_ai.provider.name=anthropic`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, cost as custom attribute (anthropic.md, client-inference.md).
- SIE call: name `{operation} {model}`, kind CLIENT, operation by task, model, latency, cost.
- Tool call: name `execute_tool {tool}`, kind INTERNAL, `gen_ai.tool.name`, evidence id (execute-tool.md).
- Gate (allowed/refused + reason code), approval wait, apply, verify wait (with result): custom `verdict.*` spans.
- **No prompts, log contents or secrets in span attributes.** Ids and digests only.
- Root span links to every `incident.json` `trace_pointers[].trace_id`.
- The run log stays the source of truth; one helper call writes both.
- Repo rules: cluster changes only via `scripts/with-cluster-lock`; context `kind-verdict` only; opaque ids; never read `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/`.

## Review Focus

1. Collector down or not configured → the agent must keep running and the run log must still be written (export failures never raise). Test: `test_record_writes_runlog_when_tracing_disabled`, `test_unreachable_endpoint_does_not_raise`.
2. Free text sneaking into spans via `outcome`/`reason_code`/`tool`/`model` → those values must match a low-cardinality pattern or be rejected. Test: `test_free_text_outcome_rejected`.
3. A run-log validation error → no span is emitted either (they never disagree). Test: `test_invalid_line_emits_no_span`.
4. 16-hex (64-bit) trace ids in `trace_pointers` → left-pad to 32 hex for the link. Test: `test_links_pad_64bit_trace_ids`.
5. Malformed or empty `trace_pointers` → no links, no crash. Test: `test_bad_trace_pointers_are_skipped`.

---

### Task 1: `verdict_common.tracing` helper

**Files:**
- Create: `verdict_common/tracing.py`
- Test: `verdict_common/tests/test_tracing.py`
- Modify: `pyproject.toml`, `uv.lock` (deps above)

**Interfaces (produces):**
- `SERVICE_NAME = "verdict-agent"`, `SEMCONV_GENAI_VERSION = "v0.1.0"`, `ENDPOINT_ENV = "VERDICT_OTLP_ENDPOINT"` (base URL, e.g. `http://127.0.0.1:4318`; unset → spans are dropped, the run log is still written).
- `incident_trace(*, runlog_path, run_id, incident_id, tier, trace_pointers=(), exporter=None, endpoint=None) -> ContextManager[AgentTrace]`: starts and ends the root span, flushes on exit, marks the root ERROR if the block raises.
- `AgentTrace.record(kind, *, component, latency_ms, ok, result_summary, args, model=None, tokens_in=0, tokens_out=0, cost_usd=0.0, tool=None, evidence_id=None, operation=None, provider=None, outcome=None, reason_code=None, error_type=None, extra=None) -> dict` returns the run-log line written. `kind ∈ {"chat","sie","tool","gate","approval","apply","verify"}`. Adds `extra.trace_id` / `extra.span_id` to the line.
- `AgentTrace.trace_id -> str` (32 hex).
- `links_from_trace_pointers(pointers) -> list[Link]`.

- [ ] Tests first: span name/kind/attributes per kind (values above); run-log line equals span (`verdict.evidence_id`, tokens, model); root links; root totals of tokens and cost; the five Review Focus tests; `test_spans_never_contain_prompt_log_or_secret` (exports to `InMemorySpanExporter`, feeds a prompt, a log line and `sk-ant-...`-shaped string through `args`/`result_summary`, greps every name/attribute/event/link/resource).
- [ ] Run, see them fail (`uv run pytest verdict_common/tests/test_tracing.py -q`).
- [ ] Implement; run until green; `uv run ruff check . && uv run ruff format --check .`.
- [ ] Commit `feat(tracing): run-log + OTel span helper for the agent`.

### Task 2: OTLP reachable from the host

**Files:**
- Modify: `platform/manifests/monitoring/otel-collector.yaml` (new Service `otel-collector-host`, NodePort, `otlp-http` 4318→30318, `otlp-grpc` 4317→30317)
- Modify: `platform/kind.yaml`, `scripts/kind-create.sh`, `scripts/lib.sh`, `scripts/urls.sh` (host ports `HOST_PORT_OTLP_HTTP=4318`, `HOST_PORT_OTLP_GRPC=4317`, same discovery as the others)
- Modify: `platform/platform.mk` (`make otlp-forward`: port-forward the collector's 4318 while the cluster predates the mapping; not under the lock)
- Docs: `docs/platform/tracing.md` (agent section)

- [ ] `make sync` under the lock; `kubectl get svc otel-collector-host` shows both NodePorts.
- [ ] Commit `feat(platform): expose collector OTLP to the host`.

### Task 3: Live check and hand-off

**Files:**
- Create: `verdict_common/tracing_demo.py` (`python -m verdict_common.tracing_demo`: one synthetic incident with every span kind and fake ids, run log in a temp dir, links to a real frontend trace when `--link-trace` is given)
- Create: `verdict_common/tests/test_tracing_live.py` (`@pytest.mark.live`: runs the demo against the collector, fetches the trace from Jaeger `/api/v3/traces/{id}`, asserts service `verdict-agent`, every span kind, the link, and greps it for the planted strings)
- Modify: `docs/platform/requests.md` (ask Sid to call the helper), `docs/platform/tracing.md`

- [ ] `make test-live` subset green; the trace shows in the Jaeger UI.
- [ ] Commit, review (code-reviewer + `codex-review:code`), push, PR into `main`.
