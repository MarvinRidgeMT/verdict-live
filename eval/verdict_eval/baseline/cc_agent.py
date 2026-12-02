"""The baseline on the claude_code route: Claude Code headless with kubectl (Bash) and the
verdict-read MCP server, nothing else.

Same model, effort, max_tokens, turn cap, wall clock and token cap as Verdict's Tier 1
(`models.tier1`). Same system prompt as the API route (rendered for this route), same input
(the full incident.json, on stdin). The answer comes back as structured output validated
against the same schema as the API route's `final_answer` tool.

Every model call and every tool call writes a run-log line, from the event stream:
- model calls: one line per API response (deduplicated by message id), with uncached input,
  output and cache tokens as the stream reports them;
- then, per model, one `reconciliation` line with whatever the result's `modelUsage` totals
  hold beyond those lines (Claude Code's side calls, and output counts the stream reports
  only as placeholders), so the run log adds up to Claude Code's own totals.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from verdict_eval import _compat
from verdict_eval.claude_route import (
    MCP_SERVER,
    ModelCall,
    StreamState,
    ToolEvent,
    build_command,
    child_env,
    classify_failure,
    hook_settings,
    mcp_config_for,
    selected_route,
    unlogged_usage,
)
from verdict_eval.config import ConfigError, TokenUsage, cost_usd, repo_path, tier1_settings

HOOK_MODULE = "verdict_eval.baseline.kubectl_hook"
ALLOWED = ["Bash(kubectl *)", f"mcp__{MCP_SERVER}"]
STDERR_TAIL = 4000
MCP_DOWN = ("failed", "needs-auth", "disabled")


def answer_schema(labels: list[str]) -> dict[str, Any]:
    """The final answer's JSON schema: the same fields as the API route's final_answer tool,
    with the label list as an enum (Claude Code validates structured output itself)."""
    from verdict_eval.baseline.agent import TOOLS

    schema = json.loads(json.dumps(next(t for t in TOOLS if t["name"] == "final_answer")))
    schema = schema["input_schema"]
    schema["properties"]["cause_label"]["enum"] = list(labels)
    return schema


def _log_line(
    ctx: Any,
    *,
    model: str | None,
    tool: str | None,
    usage: TokenUsage,
    latency_ms: float,
    ok: bool,
    summary: str,
    args: Any,
    extra: dict[str, Any],
) -> None:
    cost = 0.0
    if model:
        try:
            cost = cost_usd(ctx.cfg, model, usage)  # API list-price equivalent
        except ConfigError:
            extra = {**extra, "unpriced": True}  # the scorer reprices and fails loudly
    _compat.append_runlog(
        ctx.runlog_path,
        run_id=ctx.run_id,
        incident_id=ctx.incident_id,
        component="baseline",
        tier="baseline",
        model=model,
        tokens_in=usage.input,
        tokens_out=usage.output,
        cost_usd=round(cost, 8),
        latency_ms=round(max(0.0, latency_ms), 1),
        tool=tool,
        args_digest=_compat.args_digest(args),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=_compat.new_id("ev"),
        extra={"route": selected_route(ctx.cfg), **extra},
    )


def _log_call(ctx: Any, call: ModelCall, latency_ms: float, sha: str) -> None:
    _log_line(
        ctx,
        model=call.model,
        tool=None,
        usage=call.usage,
        latency_ms=latency_ms,
        ok=call.stop_reason != "refusal",
        summary=f"stop_reason={call.stop_reason}",
        args={"message_id": call.message_id},
        extra={
            "cache_read_tokens": call.usage.cache_read,
            "cache_write_tokens": call.usage.cache_write,
            "message_id": call.message_id,
            "prompt_sha256": sha,
        },
    )


def _log_tool(ctx: Any, ev: ToolEvent) -> None:
    name = "kubectl" if ev.name == "Bash" else ev.name
    _log_line(
        ctx,
        model=None,
        tool=name,
        usage=TokenUsage(),
        latency_ms=((ev.ended or ev.started) - ev.started) * 1000,
        ok=not ev.is_error,
        summary=ev.text.splitlines()[0] if ev.text else "",
        args=ev.input,
        extra={"claude_tool": ev.name},
    )


def _list_usd(cfg: dict[str, Any], state: StreamState) -> float:
    """API list-price equivalent of the calls so far (0 for an unpriced model: scoring
    stops on it anyway)."""
    total = 0.0
    for c in state.calls.values():
        try:
            total += cost_usd(cfg, c.model, c.usage)
        except ConfigError:
            continue
    return total


def _reader(stream: Any, out: queue.Queue) -> None:
    for line in stream:
        out.put(line)
    out.put(None)


def _prepare_dirs(ctx: Any, prompt: str, labels: list[str]) -> tuple[Path, Path, list[str]]:
    """An empty working dir and a private config dir, both outside the repo (no CLAUDE.md,
    no project settings, nothing of the eval reachable by relative path)."""
    work = Path(tempfile.mkdtemp(prefix="baseline-cc-work-"))
    conf = Path(tempfile.mkdtemp(prefix="baseline-cc-config-"))
    mcp = conf / "mcp.json"
    mcp_cfg = mcp_config_for(
        repo_path(ctx.cfg, "mcp_config", ctx.root),
        root=ctx.root,
        runlog=ctx.runlog_path,
        run_id=ctx.run_id,
        incident_id=ctx.incident_id,
        tier="baseline",
        environ=os.environ,
        reader_kubeconfig=ctx.cfg["paths"].get("reader_kubeconfig", ".secrets/reader.kubeconfig"),
    )
    mcp.write_text(json.dumps(mcp_cfg))
    settings = conf / "eval-settings.json"
    settings.write_text(json.dumps(hook_settings(ALLOWED, HOOK_MODULE)))
    cmd = build_command(
        ctx.cfg,
        system_prompt=prompt,
        json_schema=answer_schema(labels),
        mcp_config=mcp,
        settings=settings,
        tools="Bash",
    )
    return work, conf, cmd


def run_claude_code(
    ctx: Any,
    prompt: str,
    sha: str,
    labels: list[str],
    clock: Callable[[], float] = time.monotonic,
    popen: Callable[..., Any] = subprocess.Popen,
) -> dict[str, Any]:
    """Run one incident. Returns stop reason, answer, stream state, stderr tail and any
    route failure; the caller turns that into a SutResult."""
    from verdict_eval.sut import _kill_group, sut_env

    t1 = tier1_settings(ctx.cfg)
    wall, cap = float(t1["wall_s"]), int(t1["token_cap"])
    usd_cap = t1.get("list_usd_cap")
    work, conf, cmd = _prepare_dirs(ctx, prompt, labels)
    env = child_env(
        sut_env(ctx, ctx.cfg["systems"]["baseline"]["kubeconfig_key"]),
        ctx.cfg,
        config_dir=conf,
        root=ctx.root,
    )
    state, stop = StreamState(), "eof"
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    stderr_path = ctx.run_dir / "claude_stderr.log"
    start = last = clock()
    try:
        with open(stderr_path, "w") as err:
            proc = popen(
                cmd,
                cwd=work,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=err,
                env=env,
                text=True,
                start_new_session=True,
            )
            try:
                # Start reading first: a large incident must not block on a full pipe.
                lines: queue.Queue = queue.Queue()
                threading.Thread(target=_reader, args=(proc.stdout, lines), daemon=True).start()
                proc.stdin.write(json.dumps(_read_incident(ctx), indent=1))
                proc.stdin.close()
                while True:
                    left = wall - (clock() - start)
                    if left <= 0:
                        stop = "wall_cap"
                        break
                    try:
                        line = lines.get(timeout=min(1.0, left))
                    except queue.Empty:
                        continue
                    if line is None:
                        break
                    now = clock()
                    had_init = state.init is not None
                    for item in state.feed(line, now):
                        if isinstance(item, ModelCall):
                            _log_call(ctx, item, (now - last) * 1000, sha)
                            last = now
                        else:
                            _log_tool(ctx, item)
                    if not had_init and state.init is not None and mcp_unavailable(state):
                        stop = "mcp_unavailable"  # before any model call: not the system's fault
                        break
                    if state.usage.total >= cap:
                        stop = "token_cap"
                        break
                    if usd_cap is not None and _list_usd(ctx.cfg, state) >= float(usd_cap):
                        stop = "cost_cap"
                        break
                if stop == "eof":
                    try:
                        proc.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        pass  # output is complete; the process group is killed below
            finally:
                _kill_group(proc, grace_s=5)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(conf, ignore_errors=True)  # holds nothing secret; token is env-only
    for model, usage in unlogged_usage(state).items():
        _log_line(
            ctx,
            model=model,
            tool=None,
            usage=usage,
            latency_ms=0,
            ok=True,
            summary="reconciliation: result totals beyond per-call lines",
            args={"reconciliation": model},
            extra={
                "cache_read_tokens": usage.cache_read,
                "cache_write_tokens": usage.cache_write,
                "reconciliation": True,
            },
        )
    stderr_tail = stderr_path.read_text(errors="replace")[-STDERR_TAIL:]
    return {
        "stop": stop,
        "state": state,
        "returncode": proc.returncode,
        "stderr": stderr_tail,
        "failure": classify_failure(state.result, stderr_tail) if stop == "eof" else None,
    }


def _read_incident(ctx: Any) -> dict[str, Any]:
    return json.loads(Path(ctx.incident_path).read_text())


def init_summary(state: StreamState) -> dict[str, Any]:
    """What Claude Code says it started with: auth source, tools, MCP status, model, version.
    Recorded so anyone can check the run used the subscription and only the allowed tools."""
    init = state.init or {}
    return {
        "apiKeySource": init.get("apiKeySource"),
        "model": init.get("model"),
        "tools": init.get("tools"),
        "mcp_servers": init.get("mcp_servers"),
        "claude_code_version": init.get("claude_code_version"),
        "permissionMode": init.get("permissionMode"),
    }


def unexpected_tools(state: StreamState) -> list[str]:
    tools = (state.init or {}).get("tools") or []
    ok_prefix = f"mcp__{MCP_SERVER}__"
    allowed = ("Bash", "StructuredOutput")
    return [t for t in tools if t not in allowed and not t.startswith(ok_prefix)]


def mcp_unavailable(state: StreamState) -> bool:
    """verdict-read is missing, down, or up with no tools: the model would investigate blind.
    (Same rule as the agent's unavailable_servers, plus the tool-list check.)"""
    init = state.init or {}
    ours = [s for s in init.get("mcp_servers") or [] if s.get("name") == MCP_SERVER]
    if not ours or any(s.get("status") in MCP_DOWN for s in ours):
        return True
    prefix = f"mcp__{MCP_SERVER}__"
    return not any(str(t).startswith(prefix) for t in init.get("tools") or [])
