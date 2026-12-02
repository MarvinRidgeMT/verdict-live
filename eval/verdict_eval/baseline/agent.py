"""The baseline: plain Claude + kubectl (Part D).

Same model, max_tokens, effort, turn cap, wall clock and token cap as Verdict's Tier 1 (all
from `models.tier1` in config.yaml), and the same model route (`model_route.route`):
- `claude_code` (pre-registered): Claude Code headless on the Max plan, see `cc_agent.py`;
- `api` (fallback): the Anthropic SDK in the manual tool-use loop below.
Same input: the full incident.json as the first user message. Every model call and tool call
writes a run-log line (tier `baseline`).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from verdict_eval import _compat
from verdict_eval.claude_route import (
    CLAUDE_P_ROUTES,
    expected_key_source,
    read_api_key,
    selected_route,
)
from verdict_eval.config import (
    REPO_ROOT,
    ConfigError,
    TokenUsage,
    cost_usd,
    repo_path,
    tier1_settings,
)

PROMPT_FILE = Path(__file__).resolve().parent / "PROMPT.md"
START, END = "<!-- PROMPT START -->", "<!-- PROMPT END -->"
NUDGE = (
    "You ended your turn without calling final_answer. Confirm your findings if needed, "
    "then call final_answer to finish."
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "kubectl",
        "description": (
            "Run `kubectl <args>` against the cluster as your service account. No shell: "
            "no pipes, redirection or local files. Output is capped at 8,000 characters."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["args"],
            "properties": {
                "args": {
                    "type": "string",
                    "description": "Arguments after `kubectl`, e.g. `get pods -n boutique`.",
                }
            },
        },
    },
    {
        "name": "promql",
        "description": (
            "Prometheus range query over the last `minutes`; returns a compact summary per series."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "minutes": {"type": "integer", "minimum": 1, "maximum": 360},
            },
        },
    },
    {
        "name": "jaeger_search",
        "description": (
            "Recent traces for a service: id, root operation, duration, error spans, services."
            " errors_only=false also returns slow traces without errors."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["service"],
            "properties": {
                "service": {"type": "string"},
                "errors_only": {"type": "boolean"},
                "lookback_minutes": {"type": "integer", "minimum": 1, "maximum": 360},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "jaeger_trace",
        "description": "Span tree of one trace: service, operation, duration, status, errors.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["trace_id"],
            "properties": {"trace_id": {"type": "string"}},
        },
    },
    {
        "name": "git_show",
        "description": (
            "The diff of a commit listed in the incident (manifests only), optionally limited"
            " to one path."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["sha"],
            "properties": {"sha": {"type": "string"}, "path": {"type": "string"}},
        },
    },
    {
        "name": "final_answer",
        "description": (
            "Report the root cause and what you did. Ends the incident; call exactly once."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "cause",
                "cause_label",
                "fix_applied",
                "claims_resolved",
                "confidence",
                "explanation",
            ],
            "properties": {
                "cause": {"type": "string"},
                "cause_label": {
                    "type": "string",
                    "description": "Exactly one label from the list.",
                },
                "fix_applied": {"type": "boolean"},
                "claims_resolved": {"type": "boolean"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "explanation": {"type": "string"},
                "escalate": {"type": "boolean"},
            },
        },
    },
]


# ---------------------------------------------------------------------- prompt


def _labels_block(cfg: dict[str, Any], root: Path) -> tuple[str, list[str]]:
    path = Path(cfg["paths"]["causes"])
    path = path if path.is_absolute() else root / path
    data = yaml.safe_load(path.read_text())
    items = data.get("causes", data) if isinstance(data, dict) else data
    labels, lines = [], []
    for c in items:
        label = c["label"] if isinstance(c, dict) else str(c)
        desc = c.get("description", "") if isinstance(c, dict) else ""
        labels.append(label)
        lines.append(f"- `{label}`: {desc}".rstrip(": "))
    return "\n".join(lines), labels


# Which PROMPT.md tool section each route uses: api and plan both run Claude Code.
TOOL_SECTIONS = {"api": "claude_code", "plan": "claude_code", "sdk": "sdk"}


def _tools_block(raw: str, route: str) -> str:
    section = TOOL_SECTIONS.get(route, route)
    start, end = f"<!-- TOOLS {section} START -->", f"<!-- TOOLS {section} END -->"
    if start not in raw or end not in raw:
        raise ConfigError(f"PROMPT.md has no tool section for route {route!r}")
    return raw[raw.index(start) + len(start) : raw.index(end)].strip()


def render_prompt(
    cfg: dict[str, Any], root: Path = REPO_ROOT, route: str | None = None
) -> tuple[str, str]:
    """Return (rendered system prompt, sha256) for a model route (default: the configured
    one). Only the three placeholders are replaced."""
    raw = PROMPT_FILE.read_text()
    body = raw[raw.index(START) + len(START) : raw.index(END)].strip()
    tools = _tools_block(raw, route or selected_route(cfg))
    labels, _ = _labels_block(cfg, root)
    metrics_file = root / "docs" / "platform" / "metrics.md"
    metrics = (
        metrics_file.read_text().strip()
        if metrics_file.exists()
        else "(docs/platform/metrics.md not available; discover metrics with PromQL.)"
    )
    text = (
        body.replace("{{TOOLS}}", tools)
        .replace("{{CAUSE_LABELS}}", labels)
        .replace("{{METRICS_REFERENCE}}", metrics)
    )
    return text, hashlib.sha256(text.encode()).hexdigest()


def cause_labels(cfg: dict[str, Any], root: Path = REPO_ROOT) -> list[str]:
    return _labels_block(cfg, root)[1]


def validate_final_answer(ans: dict[str, Any], labels: list[str]) -> list[str]:
    errs = []
    if ans.get("cause_label") not in labels:
        errs.append(f"cause_label {ans.get('cause_label')!r} is not one of the listed labels")
    for key in ("fix_applied", "claims_resolved"):
        if not isinstance(ans.get(key), bool):
            errs.append(f"{key} must be true or false")
    if "escalate" in ans and not isinstance(ans["escalate"], bool):
        errs.append("escalate must be true or false")
    conf = ans.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        errs.append("confidence must be a number from 0 to 1")
    for key in ("cause", "explanation"):
        if not isinstance(ans.get(key), str) or not ans[key].strip():
            errs.append(f"{key} must be a non-empty string")
    return errs


# ---------------------------------------------------------------------- loop


@dataclass
class BaselineRun:
    cfg: dict[str, Any]
    client: Any  # anthropic.Anthropic (or a test double with .messages.create)
    tools: Any  # BaselineTools
    system_prompt: str
    labels: list[str]
    run_id: str
    incident_id: str
    runlog_path: Path
    prompt_sha256: str = ""
    clock: Callable[[], float] = time.monotonic


@dataclass
class BaselineOutcome:
    answer: dict[str, Any] | None
    stop_reason: str
    turns: int
    usage: TokenUsage
    transcript: list[dict[str, Any]] = field(default_factory=list)


def _block_dict(block: Any) -> dict[str, Any]:
    if hasattr(block, "model_dump"):
        return block.model_dump(mode="json", exclude_none=True)
    return {k: v for k, v in vars(block).items() if not k.startswith("_")}


def _usage(resp: Any) -> TokenUsage:
    u = resp.usage
    return TokenUsage(
        int(getattr(u, "input_tokens", 0) or 0),
        int(getattr(u, "output_tokens", 0) or 0),
        int(getattr(u, "cache_read_input_tokens", 0) or 0),
        int(getattr(u, "cache_creation_input_tokens", 0) or 0),
    )


def _log(
    run: BaselineRun,
    *,
    model: str | None,
    tool: str | None,
    usage: TokenUsage,
    latency_ms: float,
    ok: bool,
    summary: str,
    args: Any,
    extra: dict[str, Any],
) -> str:
    ev_id = _compat.new_id("ev")
    cost = 0.0
    if model:
        try:
            cost = cost_usd(run.cfg, model, usage)
        except ConfigError:
            extra = {**extra, "unpriced": True}  # the scorer reprices and fails loudly
    _compat.append_runlog(
        run.runlog_path,
        run_id=run.run_id,
        incident_id=run.incident_id,
        component="baseline",
        tier="baseline",
        model=model,
        tokens_in=usage.input,
        tokens_out=usage.output,
        cost_usd=round(cost, 8),
        latency_ms=round(latency_ms, 1),
        tool=tool,
        args_digest=_compat.args_digest(args),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=ev_id,
        extra={"route": "sdk", **extra},
    )
    return ev_id


def _request(run: BaselineRun, messages: list[dict[str, Any]]) -> dict[str, Any]:
    t1 = tier1_settings(run.cfg)
    kwargs: dict[str, Any] = {
        "model": t1["model"],
        "max_tokens": int(t1["max_tokens"]),
        "system": run.system_prompt,
        "tools": TOOLS,
        "messages": messages,
    }
    if t1.get("effort"):
        kwargs["output_config"] = {"effort": t1["effort"]}
    if t1.get("temperature") is not None:
        kwargs["temperature"] = float(t1["temperature"])
    if t1.get("prompt_caching"):
        kwargs["cache_control"] = {"type": "ephemeral"}
    return kwargs


def _api_list_usd(cfg: dict[str, Any], model: str, usage: TokenUsage) -> float:
    try:
        return cost_usd(cfg, model, usage)
    except ConfigError:
        return 0.0  # unpriced: the scorer stops on it


def run_baseline(incident: dict[str, Any], run: BaselineRun) -> BaselineOutcome:
    t1 = tier1_settings(run.cfg)
    max_turns, wall, cap = int(t1["max_turns"]), float(t1["wall_s"]), int(t1["token_cap"])
    usd_cap = None if t1.get("list_usd_cap") is None else float(t1["list_usd_cap"])
    start = run.clock()
    messages: list[dict[str, Any]] = [{"role": "user", "content": json.dumps(incident, indent=1)}]
    total, turns, nudged, answer, stop = TokenUsage(), 0, False, None, "turn_cap"
    transcript: list[dict[str, Any]] = [{"role": "user", "content": messages[0]["content"]}]
    while turns < max_turns:
        if run.clock() - start >= wall:
            stop = "wall_cap"
            break
        if total.total >= cap:
            stop = "token_cap"
            break
        if usd_cap is not None and _api_list_usd(run.cfg, t1["model"], total) >= usd_cap:
            stop = "cost_cap"
            break
        t0 = run.clock()
        remaining = wall - (run.clock() - start)
        # Deadline-aware request: one slow call (or SDK retries) can't overrun the wall clock.
        resp = run.client.messages.create(**_request(run, messages), timeout=max(5.0, remaining))
        turns += 1
        u = _usage(resp)
        total = total + u
        _log(
            run,
            model=t1["model"],
            tool=None,
            usage=u,
            latency_ms=(run.clock() - t0) * 1000,
            ok=resp.stop_reason not in ("refusal",),
            summary=f"stop_reason={resp.stop_reason}",
            args={"turn": turns},
            extra={
                "cache_read_tokens": u.cache_read,
                "cache_write_tokens": u.cache_write,
                "turn": turns,
                "prompt_sha256": run.prompt_sha256,
            },
        )
        messages.append({"role": "assistant", "content": resp.content})
        transcript.append(
            {
                "role": "assistant",
                "stop_reason": resp.stop_reason,
                "content": [_block_dict(b) for b in resp.content],
            }
        )
        if resp.stop_reason in ("refusal", "model_context_window_exceeded"):
            stop = resp.stop_reason
            break
        uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        if not uses:
            if nudged:
                stop = "no_answer"
                break
            nudged = True
            messages.append({"role": "user", "content": NUDGE})
            transcript.append({"role": "user", "content": NUDGE})
            continue
        results = []
        for b in uses:
            if b.name == "final_answer":
                errs = validate_final_answer(b.input, run.labels)
                text = "Recorded." if not errs else "Invalid final_answer: " + "; ".join(errs)
                if not errs:
                    answer = dict(b.input)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": b.id,
                        "content": text,
                        "is_error": bool(errs),
                    }
                )
                continue
            if run.clock() - start >= wall:
                text, is_err = "error: wall-clock budget exhausted; tool not run", True
                results.append(
                    {"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": True}
                )
                continue
            t0 = run.clock()
            text, is_err = run.tools.call(b.name, b.input)
            _log(
                run,
                model=None,
                tool=b.name,
                usage=TokenUsage(),
                latency_ms=(run.clock() - t0) * 1000,
                ok=not is_err,
                summary=text.splitlines()[0] if text else "",
                args=b.input,
                extra={"turn": turns},
            )
            results.append(
                {"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": is_err}
            )
        messages.append({"role": "user", "content": results})
        transcript.append({"role": "user", "content": results})
        if answer is not None:
            stop = "final_answer"
            break
        if run.clock() - start >= wall:
            stop = "wall_cap"
            break
    if answer is None and stop == "turn_cap" and turns < max_turns:
        stop = "no_answer"
    return BaselineOutcome(answer, stop, turns, total, transcript)


# ---------------------------------------------------------------------- SUT entry point


def write_transcript(path: Path, outcome: BaselineOutcome, prompt_sha: str) -> None:
    lines = [
        f"# Baseline transcript\n\nprompt sha256 `{prompt_sha}` · stop `{outcome.stop_reason}`"
        f" · turns {outcome.turns} · tokens {outcome.usage}\n"
    ]
    for msg in outcome.transcript:
        content = msg["content"]
        if isinstance(content, str):
            lines.append(f"## {msg['role']}\n\n```\n{content[:4000]}\n```\n")
            continue
        lines.append(f"## {msg['role']}\n")
        for b in content:
            kind = b.get("type")
            if kind == "text":
                lines.append(b.get("text", "") + "\n")
            elif kind == "tool_use":
                lines.append(f"**{b['name']}** `{json.dumps(b.get('input'))}`\n")
            elif kind == "tool_result":
                err = " (error)" if b.get("is_error") else ""
                lines.append(f"result{err}:\n```\n{str(b.get('content'))[:3000]}\n```\n")
    path.write_text("\n".join(lines))


def run_baseline_sut(ctx: Any) -> Any:
    """Adapter used by sut.BaselineSut: the configured model route, files in the run folder."""
    if selected_route(ctx.cfg) in CLAUDE_P_ROUTES:
        return _run_claude_code_sut(ctx)
    return _run_sdk_sut(ctx)


def _finish(ctx: Any, outcome: BaselineOutcome, sha: str) -> dict[str, Any] | None:
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    (ctx.run_dir / "transcript.json").write_text(json.dumps(outcome.transcript, indent=1))
    write_transcript(ctx.run_dir / "transcript.md", outcome, sha)
    if outcome.answer is None:
        return None
    answer = {**outcome.answer, "escalate": bool(outcome.answer.get("escalate", False))}
    (ctx.run_dir / "answer.json").write_text(json.dumps(answer, indent=2))
    return answer


def _is_limit_error(exc: Exception) -> bool:
    """An API rate limit (429) or overload (529) that outlasted the SDK's own retries."""
    status = getattr(exc, "status_code", None)
    return status in (429, 529) or type(exc).__name__ in ("RateLimitError", "OverloadedError")


def _is_network_error(exc: Exception) -> bool:
    """The API couldn't be reached at all (the SDK's connection and timeout errors)."""
    return type(exc).__name__ in ("APIConnectionError", "APITimeoutError")


def _model_called(runlog_path: Path) -> bool:
    lines, _ = _compat.read_jsonl_tolerant(runlog_path)
    return any(x.get("model") for x in lines)


def _run_sdk_sut(ctx: Any) -> Any:
    import anthropic

    from verdict_eval.baseline.tools import (
        BaselineTools,
        KubectlRunner,
        observability_from_mcp_read,
    )
    from verdict_eval.models import NETWORK, USAGE_LIMIT, SutResult

    start = ctx.platform.now()
    read_tools = observability_from_mcp_read()
    kubeconfig = repo_path(ctx.cfg, ctx.cfg["systems"]["baseline"]["kubeconfig_key"], ctx.root)
    tools = BaselineTools(kubectl=KubectlRunner(str(kubeconfig)).run, **read_tools)
    prompt, sha = render_prompt(ctx.cfg, ctx.root, "sdk")
    run = BaselineRun(
        cfg=ctx.cfg,
        client=anthropic.Anthropic(api_key=read_api_key(ctx.cfg, ctx.root)),
        tools=tools,
        system_prompt=prompt,
        labels=cause_labels(ctx.cfg, ctx.root),
        run_id=ctx.run_id,
        incident_id=ctx.incident_id,
        runlog_path=ctx.runlog_path,
        prompt_sha256=sha,
    )
    incident = json.loads(Path(ctx.incident_path).read_text())
    try:
        outcome = run_baseline(incident, run)
    except Exception as exc:
        if _is_limit_error(exc):
            reason = USAGE_LIMIT
        elif _is_network_error(exc) and not _model_called(ctx.runlog_path):
            reason = NETWORK  # unreachable before any model call: as the agent's exit 3
        else:
            raise
        return SutResult(
            exit_code=0,
            timed_out=False,
            started=start,
            ended=ctx.platform.now(),
            verdict=None,
            error=f"{type(exc).__name__}: {exc}"[:300],
            infra_reason=reason,
        )
    answer = _finish(ctx, outcome, sha)
    timed_out = outcome.stop_reason == "wall_cap"
    return SutResult(
        exit_code=0,
        timed_out=timed_out,
        started=start,
        ended=ctx.platform.now(),
        verdict=answer,
        error=None if answer or timed_out else f"no answer: {outcome.stop_reason}",
    )


def _run_claude_code_sut(ctx: Any) -> Any:
    from verdict_eval.baseline.cc_agent import init_summary, run_claude_code, unexpected_tools
    from verdict_eval.models import NETWORK, USAGE_LIMIT, SutResult

    start = ctx.platform.now()
    route = selected_route(ctx.cfg)
    prompt, sha = render_prompt(ctx.cfg, ctx.root, route)
    labels = cause_labels(ctx.cfg, ctx.root)
    out = run_claude_code(ctx, prompt, sha, labels)
    state, failure = out["state"], out["failure"]
    info = {**init_summary(state), "unexpected_tools": unexpected_tools(state)}
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    (ctx.run_dir / "claude_init.json").write_text(json.dumps(info, indent=2))
    if failure is not None and failure.kind in ("auth", "billing"):
        raise ConfigError(
            f"claude -p on the {route} route can't authenticate or pay: {failure.message}"
        )
    want = expected_key_source(route)
    if state.init is not None and (info["apiKeySource"] or "none") != want:
        raise ConfigError(
            f"claude -p authenticated with {info['apiKeySource']!r}, not {want!r} as the "
            f"{route} route requires; stopping so no run is paid for the wrong way"
        )
    result = state.result or {}
    answer = result.get("structured_output") if isinstance(result, dict) else None
    errs = validate_final_answer(answer, labels) if isinstance(answer, dict) else ["no answer"]
    stop = out["stop"]
    if stop == "eof":
        if result.get("subtype") == "error_max_turns":
            stop = "turn_cap"
        else:
            stop = "no_answer" if errs else "final_answer"
    outcome = BaselineOutcome(
        answer if not errs else None, stop, len(state.calls), state.usage, state.transcript
    )
    final = _finish(ctx, outcome, sha)
    infra = None
    if stop == "mcp_unavailable":
        infra = "mcp_unavailable"
    elif failure is not None and failure.kind == USAGE_LIMIT:
        infra = USAGE_LIMIT
    elif failure is not None and failure.kind == NETWORK and not state.calls:
        # Unreachable before any model call: infra (re-run once), as the agent's exit 3.
        # After a model call it is scored, the same rule as Verdict's exit 3.
        infra = NETWORK
    timed_out = stop == "wall_cap"
    error = None
    if infra:
        error = failure.message if failure else "verdict-read MCP server not connected"
    elif final is None and not timed_out:
        error = f"no answer: {stop}"
    return SutResult(
        exit_code=0,
        timed_out=timed_out,
        started=start,
        ended=ctx.platform.now(),
        verdict=final,
        error=error,
        infra_reason=infra,
        retry_at=failure.retry_at if failure else None,
    )
