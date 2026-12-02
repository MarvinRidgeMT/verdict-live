"""Root-cause taxonomy for Tier 1: labels and descriptions only (faults/causes.yaml).

Fix classes stay out of the prompt: the investigator names causes, the fix step proposes a patch.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from agent.tier1.model import InvestigationOutput

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "faults" / "causes.yaml"
# Copy of the public label list for branches where faults/causes.yaml (P2) isn't merged yet.
# test_taxonomy_snapshot_matches checks it against the real file whenever that exists.
SNAPSHOT = Path(__file__).resolve().parent / "causes_snapshot.yaml"


@dataclass(frozen=True)
class CauseInfo:
    label: str
    description: str


def load_taxonomy(path: Path = DEFAULT_PATH) -> tuple[CauseInfo, ...]:
    if not path.exists():
        path = SNAPSHOT
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    causes = tuple(
        CauseInfo(label=str(c["label"]), description=str(c["description"]))
        for c in doc.get("causes", [])
    )
    if not causes:
        raise ValueError(f"no causes in {path}")
    return causes


def labels(taxonomy: tuple[CauseInfo, ...]) -> frozenset[str]:
    return frozenset(c.label for c in taxonomy)


def validate_labels(out: InvestigationOutput, taxonomy: tuple[CauseInfo, ...]) -> list[str]:
    known = labels(taxonomy)
    return [
        f"unknown cause_label {h.cause_label!r}"
        for h in out.hypotheses
        if h.cause_label not in known
    ]


def to_prompt(taxonomy: tuple[CauseInfo, ...]) -> str:
    return "\n".join(f"- {c.label}: {c.description}" for c in taxonomy)
