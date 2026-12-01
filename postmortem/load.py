"""Read one incident folder `runs/<incident_id>/` into a RunBundle.

Required: incident.json, verdict.json, runlog.jsonl. Optional: evidence.json, apply.json,
verify.json, human_evidence.json (ADD-01), approval.json (the gate's approval record).
Only this folder is read: never results/, faults/ground_truth/, faults/heldout/ or faults/.runs/.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"

# doc name -> file name. The doc name is also the `read.<doc>` tool in postmortem.source lines.
FILES = {
    "incident": "incident.json",
    "verdict": "verdict.json",
    "evidence": "evidence.json",
    "apply": "apply.json",
    "verify": "verify.json",
    "human": "human_evidence.json",
    "approval": "approval.json",
}
REQUIRED = ("incident", "verdict")
VALIDATED = {"incident": "incident", "verdict": "verdict", "verify": "verify"}  # contracts on main


class RunInputError(ValueError):
    """The run folder is missing a required file or holds an invalid one."""


@dataclass(frozen=True)
class RunBundle:
    run_dir: Path
    incident: dict[str, Any]
    verdict: dict[str, Any]
    runlog: tuple[dict[str, Any], ...]  # this incident's lines only, each with `line_no` (1-based)
    evidence: dict[str, Any] | None = None
    apply: dict[str, Any] | None = None
    verify: dict[str, Any] | None = None
    human: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None

    @property
    def incident_id(self) -> str:
        return self.incident["incident_id"]

    def path(self, doc: str) -> Path:
        return self.run_dir / FILES[doc]


def parse_utc(ts: str) -> datetime:
    """Parse ISO 8601 with an offset (or Z) and return it in UTC. Naive times are refused."""
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        raise ValueError(f"timestamp {ts!r} has no UTC offset; refusing to guess the time zone")
    return dt.astimezone(UTC)


def iso(dt: datetime) -> str:
    """UTC ISO 8601 with milliseconds and Z, e.g. 2026-12-03T14:04:40.500Z."""
    utc = dt.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / f"{name}.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _read_json(path: Path, doc: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunInputError(f"{path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise RunInputError(f"{path.name}: expected a JSON object")
    if doc in VALIDATED:
        errors = list(_validator(VALIDATED[doc]).iter_errors(data))
        if errors:
            first = errors[0]
            where = "/".join(map(str, first.absolute_path)) or "<root>"
            raise RunInputError(f"{path.name}: {where}: {first.message}")
    return data


def read_runlog(path: Path, incident_id: str) -> tuple[dict[str, Any], ...]:
    """This incident's run-log lines, in file order, each copied with its 1-based `line_no`."""
    if not path.exists():
        raise RunInputError(f"{path.name}: missing")
    lines = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RunInputError(f"{path.name} line {n}: {exc}") from exc
        if line.get("incident_id") == incident_id:
            lines.append({**line, "line_no": n})
    return tuple(lines)


def load_run(run_dir: Path | str) -> RunBundle:
    run_dir = Path(run_dir)
    docs: dict[str, dict[str, Any] | None] = {}
    for doc, name in FILES.items():
        path = run_dir / name
        if not path.exists():
            if doc in REQUIRED:
                raise RunInputError(f"{name}: missing in {run_dir}")
            docs[doc] = None
            continue
        docs[doc] = _read_json(path, doc)
    incident_id = docs["incident"]["incident_id"]
    for doc, data in docs.items():
        if data is not None and data.get("incident_id", incident_id) != incident_id:
            raise RunInputError(
                f"{FILES[doc]}: incident_id {data['incident_id']} != incident.json {incident_id}"
            )
    return RunBundle(
        run_dir=run_dir, runlog=read_runlog(run_dir / "runlog.jsonl", incident_id), **docs
    )
