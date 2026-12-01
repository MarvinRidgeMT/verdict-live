"""The model-client interface Tier 1 needs, mirroring S0's spec for agent/llm.py.

S0 (`anish/agent-core`) owns the real client: `run_claude(...) -> LlmResult` wrapping
`claude -p --output-format json`, with run-log lines, list-price cost and the isolation flags
(empty temp cwd, `--tools ""`, `--strict-mcp-config`, `--no-session-persistence`,
`--max-budget-usd`, a timeout). Until that branch lands, Tier 1 codes against this Protocol;
the rebase (plan Task 8) swaps it for `agent.llm`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class LlmResult:
    text: str
    json: Any
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float
    cost_usd_list_equiv: float
    num_turns: int
    session_id: str | None
    ok: bool
    error: str | None


class LlmClient(Protocol):
    def run_claude(
        self,
        prompt: str,
        system: str,
        allowed_tools: tuple[str, ...],
        mcp_config: Path | None,
        max_turns: int,
        json_schema: dict[str, Any] | None = None,
        *,
        component: str,
        timeout_s: float | None = None,
        max_budget_usd: float | None = None,
    ) -> LlmResult: ...


class ScriptedLlm:
    """Test double: returns scripted results in order and records every call."""

    def __init__(self, responses: list[LlmResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def run_claude(
        self,
        prompt,
        system,
        allowed_tools,
        mcp_config,
        max_turns,
        json_schema=None,
        *,
        component,
        timeout_s=None,
        max_budget_usd=None,
    ):
        self.calls.append(
            {
                "prompt": prompt,
                "system": system,
                "allowed_tools": tuple(allowed_tools),
                "mcp_config": mcp_config,
                "max_turns": max_turns,
                "json_schema": json_schema,
                "component": component,
                "timeout_s": timeout_s,
                "max_budget_usd": max_budget_usd,
            }
        )
        if not self._responses:
            raise AssertionError(f"unexpected model call ({component})")
        return self._responses.pop(0)
