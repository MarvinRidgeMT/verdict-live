"""Incident memory for routing: has this playbook already fixed a near-identical incident?

Tier 0 only reads memory. Entries are written after a *verified* fix on a train run (S4's
report step, or Abhinav's store once it lands), and the store is frozen for held-out evaluation,
so memory can never learn from the test set.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class MemoryHit:
    incident_id: str
    playbook_id: str


class IncidentMemory(Protocol):
    def lookup(self, signature: dict[str, str]) -> MemoryHit | None: ...


SIGNATURE_KEYS = ("playbook_id", "cause", "target_kind", "target_name", "container")


def signature(playbook_id: str, cause: str, target: dict[str, str]) -> dict[str, str]:
    """Near-identical = same playbook, same cause, same workload and container."""
    return {
        "playbook_id": playbook_id,
        "cause": cause,
        "target_kind": target["kind"],
        "target_name": target["name"],
        "container": target.get("container", ""),
    }


class JsonlMemory:
    """One JSON object per line: the signature keys, `incident_id` and `verified`."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def lookup(self, sig: dict[str, str]) -> MemoryHit | None:
        if not self.path.is_file():
            return None
        hit = None
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if row.get("verified") is True and all(
                row.get(k, "") == sig.get(k, "") for k in SIGNATURE_KEYS
            ):
                hit = MemoryHit(
                    incident_id=str(row.get("incident_id", "")), playbook_id=sig["playbook_id"]
                )
        return hit
