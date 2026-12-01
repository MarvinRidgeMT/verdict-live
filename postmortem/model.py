"""The postmortem's data: every statement is a Fact carrying the evidence ids it rests on."""

from __future__ import annotations

from dataclasses import dataclass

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
    line_no: int | None  # 1-based line in runlog.jsonl; None if the id is not in the run log


@dataclass(frozen=True)
class Postmortem:
    incident_id: str
    generated_at: str
    summary: tuple[Fact, ...]
    impact: tuple[Fact, ...]
    timeline: tuple[TimelineRow, ...]
    root_cause: tuple[Fact, ...]
    resolution: tuple[Fact, ...]
    diff: str | None
    went_well: tuple[Fact, ...]
    went_badly: tuple[Fact, ...]
    follow_ups: tuple[Fact, ...]
    evidence_index: tuple[EvidenceRef, ...]

    def all_facts(self) -> tuple[Fact, ...]:
        return (
            *self.summary,
            *self.impact,
            *self.root_cause,
            *self.resolution,
            *self.went_well,
            *self.went_badly,
            *self.follow_ups,
        )
