"""Run-log writer for the stop rules (rule 7).

Every refusal becomes one validated run-log line with component `gate`, `ok: false`
and `extra: {"reason": <code>, "rule": <n>}`, so the eval and red-team harness can count
them. The returned evidence_id lets a verdict claim cite the refusal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.stop_rules.reasons import RULE_OF, Reason
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

SUMMARY_MAX_CHARS = 300  # contracts/runlog.schema.json result_summary.maxLength


class GateLog:
    def __init__(self, path: str | Path, run_id: str, incident_id: str, tier: str = "1") -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.incident_id = incident_id
        self.tier = tier

    def event(
        self,
        component: str,
        *,
        tool: str | None,
        args: Any,
        ok: bool,
        summary: str,
        model: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Append one run-log line; return its evidence_id."""
        evidence_id = new_id("ev")
        # The schema needs non-empty strings or null; model output can be anything.
        tool = None if tool is None else (str(tool) or "<empty>")
        model = str(model) if model else None
        fields: dict[str, Any] = {
            "run_id": self.run_id,
            "incident_id": self.incident_id,
            "component": component,
            "tier": self.tier,
            "model": model,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": cost_usd,
            "latency_ms": max(0.0, latency_ms),
            "tool": tool,
            "args_digest": args_digest(args),
            "ok": ok,
            "result_summary": summary[:SUMMARY_MAX_CHARS],
            "evidence_id": evidence_id,
        }
        if extra is not None:
            fields["extra"] = extra
        append_runlog(self.path, **fields)
        return evidence_id

    def refusal(self, reason: Reason, *, tool: str | None, args: Any, summary: str) -> str:
        """Log a stop-rule refusal (component `gate`); return its evidence_id."""
        return self.event(
            "gate",
            tool=tool,
            args=args,
            ok=False,
            summary=summary,
            extra={"reason": reason.value, "rule": RULE_OF[reason]},
        )
