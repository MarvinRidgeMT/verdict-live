"""The report's data: every statement is a Fact carrying the evidence ids it rests on."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from postmortem.timeline import TimelineRow


@dataclass(frozen=True)
class Fact:
    text: str  # one sentence, ending in a period
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    component: str
    tool: str | None
    args_digest: str | None
    line_no: int | None  # 1-based line in runlog.jsonl; None if the id is not in the run log


@dataclass(frozen=True)
class Report:
    incident_id: str
    run_id: str
    generated_at: str
    verdict_box: tuple[Fact, ...]
    verdict_fields: dict[str, Any]
    summary: tuple[Fact, ...]
    impact: tuple[Fact, ...]
    timeline: tuple[TimelineRow, ...]
    root_cause: tuple[Fact, ...]
    refuted: tuple[Fact, ...]
    resolution: tuple[Fact, ...]
    diff: str | None
    went_well: tuple[Fact, ...]
    went_badly: tuple[Fact, ...]
    follow_ups: tuple[Fact, ...]
    evidence_index: tuple[EvidenceRef, ...]
    runlog_link: str  # runlog.jsonl relative to the folder report.md is written to
    summary_by_model: bool = False
    # (sentence, reason) for model summary sentences rejected before the claim check
    summary_problems: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def all_facts(self) -> tuple[Fact, ...]:
        return (
            *self.verdict_box,
            *self.summary,
            *self.impact,
            *self.root_cause,
            *self.refuted,
            *self.resolution,
            *self.went_well,
            *self.went_badly,
            *self.follow_ups,
        )
