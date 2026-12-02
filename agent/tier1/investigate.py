"""Part A: Claude investigates with read-only tools and returns typed hypotheses.

The output is enforced with `--json-schema` and validated again here (pydantic + taxonomy
labels). One retry with the validation error; then `ask_human`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agent.runlog import RunLogger
from agent.stop_rules.gatelog import GateLog
from agent.tier1 import evidence_facts, prompts, taxonomy
from agent.tier1.clock import Tier1Clock
from agent.tier1.depgraph import DepGraph
from agent.tier1.evidence_facts import EvidenceFact
from agent.tier1.llm_port import LlmClient, LlmResult
from agent.tier1.model import InvestigationOutput, investigation_json_schema
from agent.tier1.settings import Tier1Settings
from agent.tier1.taxonomy import CauseInfo

# verdict-read (P4, .mcp.json server name "verdict-read"): read tools only, listed explicitly.
VERDICT_READ = (
    "list_pods",
    "get_resource",
    "get_events",
    "get_logs",
    "prom_query",
    "prom_instant",
    "jaeger_search",
    "jaeger_trace",
    "git_log",
    "git_show",
    "git_diff_live",
)
READ_TOOLS = tuple(f"mcp__verdict-read__{t}" for t in VERDICT_READ)
MAX_ERROR_CHARS = 500


@dataclass(frozen=True)
class AskHuman:
    reason: str  # invalid_model_output | model_error | budget_exhausted
    detail: str = ""


@dataclass(frozen=True)
class Tier1Context:
    incident_id: str
    run_id: str
    incident: dict[str, Any]
    facts: tuple[EvidenceFact, ...]
    alerting: frozenset[str]
    taxonomy: tuple[CauseInfo, ...]
    graph: DepGraph
    settings: Tier1Settings
    gatelog: GateLog
    run_log: RunLogger
    mcp_config: Path | None
    read_tools: tuple[str, ...] = field(default=READ_TOOLS)


def parse_json(result: LlmResult) -> Any:
    if result.json is not None:
        return result.json
    return json.loads(result.text)


def _prompt(ctx: Tier1Context, clock: Tier1Clock, retry_error: str | None) -> str:
    retry = ""
    if retry_error:
        retry = prompts.section(
            "Your previous answer was invalid",
            f"{retry_error[:MAX_ERROR_CHARS]}\nAnswer again, following the schema exactly.",
        )
    return prompts.join(
        clock.line(None),
        prompts.section("Incident", prompts.incident_summary(ctx.incident, ctx.alerting)),
        prompts.section(
            "Root-cause taxonomy (cause_label: description)", taxonomy.to_prompt(ctx.taxonomy)
        ),
        prompts.section("Service dependency graph (caller -> callees)", ctx.graph.to_prompt()),
        prompts.section("Evidence", evidence_facts.to_prompt(list(ctx.facts))),
        retry,
    )


def _validate(ctx: Tier1Context, result: LlmResult) -> tuple[InvestigationOutput | None, str]:
    try:
        out = InvestigationOutput.model_validate(parse_json(result))
    except (ValidationError, json.JSONDecodeError, TypeError) as exc:
        return None, f"invalid output: {exc}"
    problems = taxonomy.validate_labels(out, ctx.taxonomy)
    if problems:
        return None, "invalid output: " + "; ".join(problems)
    return out, f"{len(out.hypotheses)} hypotheses"


def _log(ctx: Tier1Context, attempt: int, ok: bool, summary: str) -> None:
    ctx.gatelog.event(
        "tier1.investigate", tool="validate", args={"attempt": attempt}, ok=ok, summary=summary
    )


def investigate(
    ctx: Tier1Context, llm: LlmClient, clock: Tier1Clock
) -> InvestigationOutput | AskHuman:
    error: str | None = None
    for attempt in (1, 2):
        if clock.exhausted:
            return AskHuman("budget_exhausted", "budget used up before the investigation")
        result = llm.run_claude(
            _prompt(ctx, clock, error),
            prompts.system_prompt("investigate"),
            ctx.read_tools,
            ctx.mcp_config,
            ctx.settings.max_turns_investigate,
            investigation_json_schema(),
            component="tier1.investigate",
            timeout_s=clock.remaining_s,
            run_log=ctx.run_log,
            budget_usd=clock.remaining_usd,
        )
        clock.spend(result.cost_usd_list_equiv, result.frontier_tokens)
        clock.tick_turns(result.num_turns)
        if not result.ok:
            _log(ctx, attempt, False, f"model error: {result.error}")
            return AskHuman("model_error", str(result.error))
        out, summary = _validate(ctx, result)
        _log(ctx, attempt, out is not None, summary)
        if out is not None:
            return out
        error = summary
    return AskHuman("invalid_model_output", error or "")
