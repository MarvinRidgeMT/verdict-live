"""Private injection records in faults/.runs/<run_id>.json (gitignored).

This is the only place that links an opaque run id to a variant id.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from faults import paths

ACTIVE_STATES = ("injecting", "active", "clearing", "dirty")


@dataclass(frozen=True)
class InjectionRecord:
    run_id: str
    variant_id: str
    family: str
    split: str
    method: str
    state: str
    created_at: str
    base_sha: str
    worktree: str
    branch: str
    onset_delay_s: int = 0
    injected_at: str | None = None
    cleared_at: str | None = None
    final_sha: str | None = None
    chosen_targets: tuple[dict[str, Any], ...] = ()   # one per fault component, in order
    commits: tuple[dict[str, Any], ...] = ()          # {sha, role, author, message, ts}
    drift: tuple[dict[str, Any], ...] = ()            # {role, target, action}
    created: tuple[dict[str, Any], ...] = ()          # objects that didn't exist at base
    snapshots: tuple[dict[str, Any], ...] = ()        # {target, object|None} before first change
    warnings: tuple[str, ...] = ()

    def evolve(self, **changes: Any) -> InjectionRecord:
        return replace(self, **changes)

    def fault_commits(self) -> list[str]:
        return [c["sha"] for c in self.commits if c["role"] == "fault"]


def record_path(run_id: str, runs_dir: Path | None = None) -> Path:
    return (runs_dir or paths.RUNS_DIR) / f"{run_id}.json"


def save(rec: InjectionRecord, runs_dir: Path | None = None) -> None:
    path = record_path(rec.run_id, runs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(rec), indent=2, sort_keys=True))
    tmp.replace(path)


def _from_dict(d: dict[str, Any]) -> InjectionRecord:
    tuples = ("chosen_targets", "commits", "drift", "created", "snapshots", "warnings")
    return InjectionRecord(**{k: tuple(v) if k in tuples else v for k, v in d.items()})


def load(run_id: str, runs_dir: Path | None = None) -> InjectionRecord:
    path = record_path(run_id, runs_dir)
    if not path.exists():
        raise KeyError(f"no injection record for run {run_id!r}")
    return _from_dict(json.loads(path.read_text()))


def all_records(runs_dir: Path | None = None) -> list[InjectionRecord]:
    directory = runs_dir or paths.RUNS_DIR
    if not directory.is_dir():
        return []
    return [_from_dict(json.loads(p.read_text())) for p in sorted(directory.glob("*.json"))]


def active(runs_dir: Path | None = None) -> list[InjectionRecord]:
    return [r for r in all_records(runs_dir) if r.state in ACTIVE_STATES]
