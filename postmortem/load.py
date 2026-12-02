"""Read one run into a RunBundle.

Two layouts (docs/integration/README.md, "Where things go"):
- live: the agent's folder `runs/<run_id>/` (verdict.json, evidence.json, runlog.jsonl) and the
  incident folder `runs/<incident_id>/` (incident.json, apply.json, verify.json);
- recorded fixtures: everything in one folder.
Each document is read from the run folder first, then the incident folder.

Required: incident.json, verdict.json, runlog.jsonl. Optional: evidence.json, apply.json,
verify.json, human_evidence.json (ADD-01), approval.json (the gate's approval record).
Every file is resolved (symlinks followed) and must sit under the runs root, and nothing
under the repo's faults tree or results folder is ever read (the report needs neither).

Run identity: the run folder's name when it is a run id (some agent line must carry it), else
the one run id the incident's agent lines share. Only that run's lines are citable.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = REPO_ROOT / "contracts"
# Never read from here (CLAUDE.md: fault answers and run state must not be reachable from tool
# code). The whole faults tree is refused, so no protected sub-folder needs naming here.
FORBIDDEN_PARTS = ("faults", "results")
FORBIDDEN = tuple(REPO_ROOT / p for p in FORBIDDEN_PARTS)
RUNS_ROOT = REPO_ROOT / "runs"  # production runs root; tests point this at a temp folder
RUN_ID = re.compile(r"^run-[0-9a-f]{12}$")
# Components that write while making the report; never the agent's run identity.
OWN_COMPONENTS = ("report", "postmortem")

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
# Documents without a contract on main yet: the keys this package reads, with their types.
REQUIRED_KEYS: dict[str, dict[str, type | tuple[type, ...]]] = {
    "apply": {"outcome": str, "contract": str, "ended": str},
    "approval": {"approved": bool, "by": str, "at": str},
    "evidence": {"facts": list},
    "human": {"timeline": list, "claims": list},
}


class RunInputError(ValueError):
    """The run folder is missing a required file or holds an invalid one."""


@dataclass(frozen=True)
class RunBundle:
    run_dir: Path  # resolved; holds verdict.json and runlog.jsonl
    incident: dict[str, Any]
    verdict: dict[str, Any]
    runlog: tuple[dict[str, Any], ...]  # this incident's and run's lines, each with `line_no`
    evidence: dict[str, Any] | None = None
    apply: dict[str, Any] | None = None
    verify: dict[str, Any] | None = None
    human: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    incident_dir: Path | None = None  # resolved runs/<incident_id>/ (may equal run_dir)
    run_id: str = ""
    runs_root: Path | None = None
    paths: dict[str, Path] = field(default_factory=dict)  # doc -> resolved file that was read

    @property
    def incident_id(self) -> str:
        return self.incident["incident_id"]

    @property
    def runlog_path(self) -> Path:
        return self.run_dir / "runlog.jsonl"

    def path(self, doc: str) -> Path:
        return self.paths.get(doc) or self.run_dir / FILES[doc]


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
    for key, kind in REQUIRED_KEYS.get(doc, {}).items():
        if not isinstance(data.get(key), kind) or isinstance(data.get(key), bool) != (kind is bool):
            raise RunInputError(f"{path.name}: missing or invalid {key!r}")
    if doc in VALIDATED:
        errors = list(_validator(VALIDATED[doc]).iter_errors(data))
        if errors:
            first = errors[0]
            where = "/".join(map(str, first.absolute_path)) or "<root>"
            raise RunInputError(f"{path.name}: {where}: {first.message}")
    return data


def read_runlog(
    path: Path, incident_id: str, run_id: str | None = None
) -> tuple[dict[str, Any], ...]:
    """This incident's (and run's) lines, in file order, each copied with its 1-based `line_no`.

    Every nonblank line of the file is parsed and checked against the run-log contract first,
    and an evidence id used twice anywhere in the file is refused: a second line must never be
    able to supply payload for an id the report cites.
    """
    if not path.exists():
        raise RunInputError(f"{path.name}: missing")
    lines, seen = [], {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RunInputError(f"{path.name} line {n}: {exc}") from exc
        if not isinstance(line, dict):
            raise RunInputError(f"{path.name} line {n}: not a JSON object")
        errors = list(_validator("runlog").iter_errors(line))
        if errors:
            where = "/".join(map(str, errors[0].absolute_path)) or "<root>"
            raise RunInputError(f"{path.name} line {n}: {where}: {errors[0].message}")
        ev = line["evidence_id"]
        if ev in seen:
            raise RunInputError(
                f"{path.name} line {n}: duplicate evidence_id {ev} (line {seen[ev]})"
            )
        seen[ev] = n
        if line["incident_id"] != incident_id or (run_id and line["run_id"] != run_id):
            continue
        lines.append({**line, "line_no": n})
    return tuple(lines)


def _safe(path: Path, root: Path) -> Path:
    """`path` resolved (symlinks followed); refused under a forbidden root or outside `root`."""
    resolved = path.resolve()
    for bad in FORBIDDEN:
        bad = bad.resolve()
        if resolved == bad or bad in resolved.parents:
            raise RunInputError(f"refusing to read {path}: under {bad.name}/ (forbidden)")
    if resolved != root and root not in resolved.parents:
        raise RunInputError(f"refusing to read {path}: outside the runs root {root}")
    return resolved


def _root(runs_root: Path | None) -> Path:
    return (runs_root or RUNS_ROOT).resolve()


def resolve_run(arg: str | Path, runs_root: Path | None = None) -> tuple[Path, Path]:
    """(run_dir, incident_dir) for a run folder path or a run id / folder name under runs/."""
    root = _root(runs_root)
    given = Path(arg)
    candidate = given if given.exists() or given.is_absolute() else root / given
    run_dir = _safe(candidate, root)
    missing = [n for n in ("verdict.json", "runlog.jsonl") if not (run_dir / n).is_file()]
    if missing:
        raise RunInputError(
            f"{', '.join(missing)}: missing in {candidate}; pass the run folder or run id "
            "(the agent's runs/<run_id>/, not the incident folder)"
        )
    verdict = _read_json(_safe(run_dir / "verdict.json", root), "verdict")
    incident_id = verdict["incident_id"]
    incident_dir = run_dir if run_dir.name == incident_id else _safe(root / incident_id, root)
    return run_dir, incident_dir


def _run_identity(path: Path, run_dir: Path, incident_id: str) -> str:
    lines = read_runlog(path, incident_id)
    agent_runs = {x["run_id"] for x in lines if not x["component"].startswith(OWN_COMPONENTS)}
    if RUN_ID.match(run_dir.name):
        run_id = run_dir.name
        if run_id not in agent_runs:
            raise RunInputError(
                f"runlog.jsonl: no run-log line of {incident_id} has run id {run_id}"
            )
    elif len(agent_runs) == 1:
        run_id = next(iter(agent_runs))
    elif agent_runs:
        raise RunInputError(f"runlog.jsonl: mixed runs for {incident_id}: {sorted(agent_runs)}")
    else:
        raise RunInputError(f"runlog.jsonl: no agent run-log lines for {incident_id}")
    env = os.environ.get("VERDICT_RUN_ID")
    if env and env != run_id:
        raise RunInputError(f"VERDICT_RUN_ID={env} but this folder is run {run_id}")
    return run_id


def load_run(arg: Path | str, *, runs_root: Path | None = None) -> RunBundle:
    root = _root(runs_root)
    run_dir, incident_dir = resolve_run(arg, root)
    docs: dict[str, dict[str, Any] | None] = {}
    paths: dict[str, Path] = {}
    for doc, name in FILES.items():
        found = next((d / name for d in (run_dir, incident_dir) if (d / name).exists()), None)
        if found is None:
            if doc in REQUIRED:
                raise RunInputError(f"{name}: missing in {run_dir} and {incident_dir}")
            docs[doc] = None
            continue
        paths[doc] = _safe(found, root)
        docs[doc] = _read_json(paths[doc], doc)
    incident_id = docs["incident"]["incident_id"]
    for doc, data in docs.items():
        if data is not None and data.get("incident_id", incident_id) != incident_id:
            raise RunInputError(
                f"{FILES[doc]}: incident_id {data['incident_id']} != incident.json {incident_id}"
            )
    runlog = _safe(run_dir / "runlog.jsonl", root)
    run_id = _run_identity(runlog, run_dir, incident_id)
    return RunBundle(
        run_dir=run_dir,
        incident_dir=incident_dir,
        run_id=run_id,
        runs_root=root,
        paths=paths,
        runlog=read_runlog(runlog, incident_id, run_id),
        **docs,
    )


def reload(bundle: RunBundle) -> RunBundle:
    """The same bundle with the run log read again (after the report appended lines)."""
    return replace(
        bundle, runlog=read_runlog(bundle.runlog_path, bundle.incident_id, bundle.run_id)
    )
