"""Reference Tier 1 loop with the ADD-07 stop rules wired in.

The model never sees a tool directly: every call goes through `StopRuleGate`. After a
write, the loop runs verify itself (blocking, with the verify contract's own window) at
the end of that turn, and before accepting any declaration. The verdict's `status` comes
from `finalize_verdict`. If the budget runs out first, the loop declares `ask_human` with
the model's latest cause set (rule 6).

Sid's real loop can call `run_tier1` with an adapter implementing `Model`, or reuse the
gate, clock and guard directly; see README.md.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from agent.stop_rules.clock import Clock, render_turn_header
from agent.stop_rules.gate import GateState, SignatureCheck, StopRuleGate, VerifyRecord
from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.reasons import Reason
from agent.stop_rules.verdict_guard import escalation_verdict, finalize_verdict

STOP_RULES_PROMPT = (Path(__file__).parent / "PROMPT.md").read_text(encoding="utf-8")
RESULT_MAX_CHARS = 4000  # per tool result shown to the model

Tool = Callable[[dict[str, Any]], Any]
VerifyFn = Callable[[str], Mapping[str, Any]]


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelTurn:
    """One model response: tool calls to run, its current cause set, an optional verdict."""

    tool_calls: list[ToolCall] = field(default_factory=list)
    cause_set: list[dict[str, Any]] | None = None
    declare: dict[str, Any] | None = None
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class Model(Protocol):
    def turn(self, system: str, user: str) -> ModelTurn: ...


@dataclass(frozen=True)
class LoopConfig:
    budget_s: float
    turn_budget: int
    write_tools: frozenset[str]
    read_tools: frozenset[str]
    coverage_level: float = 0.9


@dataclass
class _Run:
    gate: StopRuleGate
    log: GateLog
    clock: Clock
    tools: Mapping[str, Tool]
    verify_fn: VerifyFn
    signature_ok: SignatureCheck | None
    cause_set: list[dict[str, Any]] = field(default_factory=list)


def run_tier1(
    *,
    model: Model,
    tools: Mapping[str, Tool],
    verify_fn: VerifyFn,
    incident_id: str,
    run_id: str,
    runlog_path: str | Path,
    config: LoopConfig,
    system_prompt: str,
    now: Callable[[], float] = time.monotonic,
    signature_ok: SignatureCheck | None = None,
) -> dict[str, Any]:
    """Run until the model declares or the budget runs out. Returns the final verdict."""
    log = GateLog(runlog_path, run_id, incident_id)
    run = _Run(
        gate=StopRuleGate(
            incident_id,
            write_tools=config.write_tools,
            read_tools=config.read_tools,
            log=log,
        ),
        log=log,
        clock=Clock(config.budget_s, config.turn_budget, now=now),
        tools=tools,
        verify_fn=verify_fn,
        signature_ok=signature_ok,
    )
    system = f"{system_prompt.rstrip()}\n\n{STOP_RULES_PROMPT}"
    feedback: list[dict[str, Any]] = []
    while True:
        snap = run.clock.snapshot(run.gate.last_verify)
        if snap.exhausted:
            return _escalate(run, config, Reason.BUDGET_EXHAUSTED_NO_DECISION, "budget ran out")
        user = _user_prompt(render_turn_header(snap, run.gate.state.value), feedback)
        turn = _call_model(run, model, system, user)
        if turn is None:
            return _escalate(run, config, Reason.MODEL_ERROR_NO_DECISION, "model call failed")
        if turn.cause_set is not None:
            run.cause_set = turn.cause_set
        feedback = [_run_tool(run, call) for call in turn.tool_calls]
        if run.gate.state is GateState.AWAITING_VERIFY:
            feedback.append(_run_verify(run))  # rule 3: wait for recovery before declaring
        if turn.declare is None:
            continue
        verdict, rejection = _try_declare(run, turn.declare)
        if verdict is not None:
            return verdict
        feedback.append({"declare_rejected": rejection})


def _call_model(run: _Run, model: Model, system: str, user: str) -> ModelTurn | None:
    """One model turn, logged. None if the call failed (the loop then hands off, rule 6)."""
    run.clock.tick_turn()
    try:
        turn = model.turn(system, user)
        if not isinstance(turn, ModelTurn):
            raise TypeError(f"model returned {type(turn).__name__}, not ModelTurn")
    except Exception as exc:  # noqa: BLE001 - any model failure ends in an ask_human hand-off
        run.log.event(
            "tier1.model",
            tool=None,
            args={"turn": run.clock.turns_used},
            ok=False,
            summary=f"model error: {type(exc).__name__}",
        )
        return None
    _log_model_turn(run, turn)
    return turn


def _try_declare(run: _Run, draft: Any) -> tuple[dict[str, Any] | None, str]:
    """(verdict, "") if accepted, else (None, why) to hand back to the model."""
    awaiting = run.gate.state is GateState.AWAITING_VERIFY
    is_hand_off = isinstance(draft, Mapping) and draft.get("decision") == "ask_human"
    if awaiting and not is_hand_off:
        # Verify is unavailable; only an ask_human hand-off (status unverified) may go out.
        return None, "verify has not returned yet; declare again, or declare ask_human"
    try:
        return finalize_verdict(draft, gate=run.gate, log=run.log), ""
    except Exception as exc:  # noqa: BLE001 - malformed model output goes back to the model
        return None, str(exc)[:RESULT_MAX_CHARS]


def _escalate(run: _Run, config: LoopConfig, reason: Reason, detail: str) -> dict[str, Any]:
    return escalation_verdict(
        gate=run.gate,
        log=run.log,
        reason=reason,
        cause_set=run.cause_set,
        coverage_level=config.coverage_level,
        detail=detail,
    )


def _user_prompt(header: str, feedback: list[dict[str, Any]]) -> str:
    lines = [header]
    if feedback:
        lines.append("[results]")
        lines.extend(json.dumps(item, default=str) for item in feedback)
    return "\n".join(lines)


def _log_model_turn(run: _Run, turn: ModelTurn) -> None:
    run.log.event(
        "tier1.model",
        tool=None,
        args={"turn": run.clock.turns_used},
        ok=True,
        summary=(
            f"turn {run.clock.turns_used}: {len(turn.tool_calls)} tool calls, "
            f"declare={turn.declare is not None}"
        ),
        model=turn.model,
        tokens_in=turn.tokens_in,
        tokens_out=turn.tokens_out,
        cost_usd=turn.cost_usd,
    )


def _run_tool(run: _Run, call: ToolCall) -> dict[str, Any]:
    # Recomputed per call: a slow model turn can cross the 80% line mid-turn.
    wrap_up = run.clock.snapshot(run.gate.last_verify).wrap_up
    decision = run.gate.check(call.name, call.args, wrap_up=wrap_up)
    if not decision.allowed:
        return {"tool": call.name, **decision.as_tool_result()}
    fn = run.tools.get(call.name)
    if fn is None:
        ev = run.log.event(
            "tier1.tool", tool=call.name, args=call.args, ok=False, summary="unknown_tool"
        )
        return {"tool": call.name, "evidence_id": ev, "error": "unknown_tool"}
    is_write = run.gate.is_write(call.name)
    started = time.monotonic()
    try:
        result: Any = fn(call.args)
        ok = True
    except Exception as exc:  # noqa: BLE001 - any tool failure is reported to the model
        result, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
    if is_write:
        # Even a failed write may have changed the cluster, so it still needs a verify.
        run.gate.record_write()
    text = json.dumps(result, default=str)
    ev = run.log.event(
        "tier1.tool",
        tool=call.name,
        args=call.args,
        ok=ok,
        summary=text,
        latency_ms=(time.monotonic() - started) * 1000,
        extra={"write": is_write},
    )
    return {"tool": call.name, "evidence_id": ev, "result": text[:RESULT_MAX_CHARS]}


def _run_verify(run: _Run) -> dict[str, Any]:
    incident_id = run.gate.incident_id
    started = time.monotonic()
    try:
        result = run.verify_fn(incident_id)
    except Exception as exc:  # noqa: BLE001 - verify unavailable: stay blocked, retry next turn
        ev = run.log.event(
            "tier1.verify",
            tool="verify",
            args={"incident_id": incident_id},
            ok=False,
            summary=f"verify error: {type(exc).__name__}",
            latency_ms=(time.monotonic() - started) * 1000,
        )
        return {"verify": "error", "evidence_id": ev, "note": "writes stay blocked; retrying"}
    pending = VerifyRecord.from_result(
        result,
        incident_id,
        evidence_id="ev-000000000000",  # replaced by this call's run-log id below
        captured_at=run.clock.now(),
        signature_ok=run.signature_ok,
        not_before=run.gate.last_write_at,
    )
    contract = result.get("contract", "") if isinstance(result, Mapping) else ""
    ev = run.log.event(
        "tier1.verify",
        tool="verify",
        args={"incident_id": incident_id},
        ok=pending.passed,
        summary=f"verify {'pass' if pending.passed else 'fail'}",
        latency_ms=(time.monotonic() - started) * 1000,
        extra={"contract": str(contract)},
    )
    record = replace(pending, evidence_id=ev)
    run.gate.record_verify(record)
    return {
        "verify": "pass" if record.passed else "fail",
        "evidence_id": ev,
        "failing_checks": _failing_checks(result),
    }


def _failing_checks(result: Any) -> list[str]:
    if not isinstance(result, Mapping):
        return ["<malformed verify result>"]
    checks = result.get("checks")
    if not isinstance(checks, list):
        return ["<malformed verify result>"]
    return [str(c.get("name")) for c in checks if isinstance(c, Mapping) and not c.get("pass")]
