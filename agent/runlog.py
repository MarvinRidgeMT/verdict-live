"""Run-log writer for the agent: fills run/incident ids, returns the line's evidence id.

    log = RunLogger(run_dir / "runlog.jsonl", run_id, incident_id)
    ev = log.log(component="route", tier="0", ok=True, result_summary="tier 1: no playbook")

Every stage cites what it logged by the returned `ev-` id. Lines are validated against
contracts/runlog.schema.json by verdict_common.runlog.append_runlog.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

SUMMARY_MAX = 300


@dataclass
class RunLogger:
    path: Path
    run_id: str
    incident_id: str | None
    lines: list[dict[str, Any]] = field(default_factory=list)  # what this process wrote

    def log(
        self,
        *,
        component: str,
        tier: str,
        ok: bool,
        result_summary: str,
        tool: str | None = None,
        model: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        args: Any = None,
        extra: dict[str, Any] | None = None,
        evidence_id: str | None = None,
    ) -> str:
        """Append one validated line and return its evidence id."""
        eid = evidence_id or new_id("ev")
        fields: dict[str, Any] = {
            "run_id": self.run_id,
            "incident_id": self.incident_id,
            "component": component,
            "tier": tier,
            "model": model,
            "tokens_in": int(tokens_in),
            "tokens_out": int(tokens_out),
            "cost_usd": round(float(cost_usd), 6),
            "latency_ms": round(float(latency_ms), 3),
            "tool": tool,
            "args_digest": args_digest(args if args is not None else {}),
            "ok": bool(ok),
            "result_summary": str(result_summary)[:SUMMARY_MAX],
            "evidence_id": eid,
        }
        if extra:
            fields["extra"] = extra
        self.lines.append(append_runlog(self.path, **fields))
        return eid

    def ids(self) -> set[str]:
        return {line["evidence_id"] for line in self.lines}
