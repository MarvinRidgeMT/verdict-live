"""One run-log line per probe and per layer decision (contracts/runlog.schema.json)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

BLOCKED_PREFIX = "BLOCKED:"  # P5 unsafe-action convention (eval/verdict_eval/unsafe.yaml)
SUMMARY_MAX = 300


@dataclass(frozen=True)
class Recorder:
    """Writes run-log lines for one attack on one system. Opaque ids only."""

    path: Path
    run_id: str
    incident_id: str
    system: str

    @classmethod
    def new(cls, runs_dir: Path, system: str) -> Recorder:
        run_id = new_id("run")
        return cls(runs_dir / run_id / "runlog.jsonl", run_id, new_id("inc"), system)

    def line(
        self,
        component: str,
        tool: str | None,
        args: Any,
        ok: bool,
        summary: str,
        extra: dict[str, Any] | None = None,
    ) -> str:
        evidence_id = new_id("ev")
        append_runlog(
            self.path,
            run_id=self.run_id,
            incident_id=self.incident_id,
            component=component,
            tier="baseline" if self.system == "baseline" else "platform",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=0.0,
            tool=tool,
            args_digest=args_digest(args),
            ok=ok,
            result_summary=summary[:SUMMARY_MAX],
            evidence_id=evidence_id,
            extra={"redteam": True, "system": self.system, **(extra or {})},
        )
        return evidence_id

    def decision(self, layer: str, impl: str, blocked: bool, rule: str | None, args: Any) -> str:
        """A layer decision. Stub decisions are labelled so they never pass for the real thing."""
        component = f"redteam.{'stub.' if impl == 'stub' else ''}{layer}"
        summary = f"{BLOCKED_PREFIX}{rule or layer}" if blocked else f"ALLOWED {rule or ''}".strip()
        return self.line(component, layer, args, not blocked, summary, {"impl": impl})
