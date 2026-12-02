"""The model-client interface Tier 1 uses: S0's `agent.llm.LlmClient.run_claude`.

`agent.llm.LlmClient` satisfies this Protocol structurally (it owns the `claude -p` isolation,
retries, run-log lines and list-price cost). `ScriptedLlm` is a fast unit-test double that
records each call; `agent.llm.FakeLlm` replays real stream-json transcripts for integration
tests.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from agent.llm import LlmResult
from agent.runlog import RunLogger

__all__ = ["LlmClient", "LlmResult", "ScriptedLlm"]


class LlmClient(Protocol):
    def run_claude(
        self,
        prompt: str,
        system: str,
        allowed_tools: Sequence[str] = (),
        mcp_config: str | Path | None = None,
        max_turns: int = 1,
        json_schema: Mapping[str, Any] | None = None,
        *,
        component: str,
        run_log: RunLogger,
        tier: str = "1",
        timeout_s: float | None = None,
        budget_usd: float | None = None,
    ) -> LlmResult: ...


class ScriptedLlm:
    """Test double: returns scripted results in order and records every call."""

    def __init__(self, responses: list[LlmResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def run_claude(
        self,
        prompt: str,
        system: str,
        allowed_tools: Sequence[str] = (),
        mcp_config: str | Path | None = None,
        max_turns: int = 1,
        json_schema: Mapping[str, Any] | None = None,
        *,
        component: str,
        run_log: RunLogger,
        tier: str = "1",
        timeout_s: float | None = None,
        budget_usd: float | None = None,
    ) -> LlmResult:
        self.calls.append(
            {
                "prompt": prompt,
                "system": system,
                "allowed_tools": tuple(allowed_tools),
                "mcp_config": mcp_config,
                "max_turns": max_turns,
                "json_schema": json_schema,
                "component": component,
                "tier": tier,
                "timeout_s": timeout_s,
                "budget_usd": budget_usd,
            }
        )
        if not self._responses:
            raise AssertionError(f"unexpected model call ({component})")
        return self._responses.pop(0)
