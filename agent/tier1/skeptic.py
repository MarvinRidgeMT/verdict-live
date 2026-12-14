"""Part C: the Skeptic tries to refute the single top cause before any fix is proposed.

A second `claude -p` call with an adversarial prompt proposes one typed check and the result
that would refute the cause; code runs the check. The check counts only if it can actually tell
"cause real" from "cause not real" (review rule R10): its kind must suit the cause's label
(`REFUTERS`), and it must test the cause's own object, its service, or a direct caller. An
`unknown` result never refutes, and a Skeptic that fails or answers badly never changes the
answer. One round per incident (enforced by the loop).
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from agent.tier1 import evidence_facts, prompts
from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.depgraph import DepGraph
from agent.tier1.investigate import Tier1Context, parse_json
from agent.tier1.llm_port import LlmClient
from agent.tier1.model import NoTraffic, Observation, SkepticOutput, skeptic_json_schema
from agent.tier1.observe import CheckResult, Telemetry, check

OBJ = "object_field_equals"
# Check kinds whose outcome differs between "this cause is real" and "it is not".
REFUTERS: dict[str, frozenset[str]] = {
    "networkpolicy_blocks_dependency": frozenset({"no_traffic", OBJ}),
    # No `no_traffic`: established connections outlive the endpoints (NON_DISCRIMINATING).
    "service_selector_mismatch": frozenset({"endpoint_count", OBJ}),
    "memory_limit_too_low": frozenset({"restarts_rising", OBJ}),
    "cpu_limit_too_low": frozenset({"latency_p95_above", OBJ}),
    "missing_env_var": frozenset({"restarts_rising", "error_rate_above", OBJ}),
    "wrong_env_value": frozenset({"error_rate_above", "no_traffic", "restarts_rising", OBJ}),
    "probe_misconfigured": frozenset({"endpoint_count", "restarts_rising", OBJ}),
    "bad_image_tag": frozenset({"endpoint_count", OBJ}),
    "unschedulable_resources": frozenset({"endpoint_count", OBJ}),
    "rollout_strategy_blocks": frozenset({OBJ}),
    "injected_latency": frozenset({"latency_p95_above", OBJ}),
    "configmap_value_wrong": frozenset({"error_rate_above", "no_traffic", OBJ}),
    "benign_noise": frozenset({"error_rate_above", "latency_p95_above", "restarts_rising"}),
}


@dataclass(frozen=True)
class SkepticOutcome:
    refuted: bool
    accepted: bool  # the proposed check was a valid refuter for this cause
    observation: Observation | None
    check: CheckResult | None
    reason: str
    evidence_id: str = ""


def _subjects(obs: Observation) -> set[str]:
    raw = obs.model_dump(by_alias=True)
    return {str(raw[k]) for k in ("from", "to", "service", "deployment") if k in raw}


def check_is_relevant(cause: Candidate, obs: Observation, graph: DepGraph) -> tuple[bool, str]:
    if obs.kind not in REFUTERS.get(cause.cause_label, frozenset()):
        return False, f"{obs.kind} is not a valid refuter for {cause.cause_label}"
    if obs.kind == OBJ:
        target = f"{obs.object_kind}/boutique/{obs.name}"
        ok = target == cause.target  # the cause's own object, not a namesake of another kind
        return ok, "" if ok else "object is not the cause's target object"
    if cause.service is None:
        return False, "cause sits on no known service"
    if isinstance(obs, NoTraffic):  # the edge itself must touch the cause's service
        ok = cause.service in (obs.to, obs.from_)
        return ok, "" if ok else "traffic check does not involve the cause's service"
    callers = {s for s in graph.services if cause.service in graph.calls(s)}
    ok = bool(_subjects(obs) & ({cause.service} | callers))
    return ok, "" if ok else "check is not about the cause's service or a direct caller"


def _prompt(ctx: Tier1Context, clock: Tier1Clock, cause: Candidate, retry: str | None) -> str:
    preds = "\n".join(
        f"- {prompts.as_json(o.model_dump(by_alias=True, mode='json'))} -> code says {c.verdict}"
        for o, c in zip(cause.observations, cause.checks, strict=False)
    )
    facts = [f for f in ctx.facts if f.evidence_id in cause.supporting]
    return prompts.join(
        clock.line(None),
        prompts.section(
            "Cause under review", f"{cause.cause_label} on {cause.target} (service {cause.service})"
        ),
        prompts.section("Its predictions, checked by code", preds or "(none)"),
        prompts.section("Evidence cited for it", evidence_facts.to_prompt(facts)),
        prompts.section("All evidence", evidence_facts.to_prompt(list(ctx.facts))),
        prompts.section("Service dependency graph (caller -> callees)", ctx.graph.to_prompt()),
        prompts.section("Your previous answer was invalid", retry) if retry else "",
    )


def _ask(ctx, llm, clock, cause) -> SkepticOutput | str:
    """The Skeptic's answer, or a reason string when there is none (never raises)."""
    retry: str | None = None
    for _ in (1, 2):
        if clock.exhausted:
            return "budget exhausted"
        result = llm.run_claude(
            _prompt(ctx, clock, cause, retry),
            prompts.system_prompt("skeptic"),
            ctx.read_tools,
            ctx.mcp_config,
            ctx.settings.max_turns_skeptic,
            skeptic_json_schema(),
            component="tier1.skeptic",
            timeout_s=clock.remaining_s,
            run_log=ctx.run_log,
            budget_usd=clock.remaining_usd,
        )
        clock.spend(result.cost_usd_list_equiv, result.frontier_tokens)
        clock.tick_turns(result.num_turns)
        if not result.ok:
            return f"model error: {result.error}"
        try:
            return SkepticOutput.model_validate(parse_json(result))
        except (ValidationError, ValueError, TypeError) as exc:
            retry = f"invalid output: {str(exc)[:500]}"
    return retry or "invalid output"


def challenge(
    ctx: Tier1Context, llm: LlmClient, clock: Tier1Clock, cause: Candidate, telemetry: Telemetry
) -> SkepticOutcome:
    answer = _ask(ctx, llm, clock, cause)
    if isinstance(answer, str):
        outcome = SkepticOutcome(False, False, None, None, answer)
    else:
        obs = answer.refuting_check
        accepted, why = check_is_relevant(cause, obs, ctx.graph)
        result = check(obs, telemetry) if accepted else None
        refuted = result is not None and result.verdict == answer.refutes_if
        reason = why or (
            f"check {result.verdict}, refutes if {answer.refutes_if}" if result else ""
        )
        outcome = SkepticOutcome(refuted, accepted, obs, result, reason)
    ev = ctx.gatelog.event(
        "tier1.skeptic",
        tool=outcome.observation.kind if outcome.observation else None,
        args={"cause": f"{cause.cause_label}@{cause.target}"},
        ok=True,
        summary=f"refuted={outcome.refuted}: {outcome.reason}",
        extra={
            "refuted": [{"cause": cause.cause_label, "reason": outcome.reason}]
            if outcome.refuted
            else [],
            "accepted": outcome.accepted,
            "query": outcome.check.query if outcome.check else None,
        },
    )
    return SkepticOutcome(
        outcome.refuted, outcome.accepted, outcome.observation, outcome.check, outcome.reason, ev
    )
