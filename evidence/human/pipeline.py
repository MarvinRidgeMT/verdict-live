"""Chat thread -> <run-dir>/human_evidence.json (ADD-01, smallest version: text threads only).

Runs inside `python -m evidence` right after evidence.json is written, so human text can never
change the evidence facts or the route, and the file exists before the agent starts. Steps:
read the thread(s) in runs/<incident_id>/human/, one timeline row per message, claims per
message (GLiNER2 through evidence/sie.py, or rules), one check per claim against evidence.json
facts and the incident snapshot, validate against the draft schema, write atomically.

Every timeline and claim `evidence_id` is its own run-log line in <run-dir>/runlog.jsonl with
the evidence step's run id (`human.message`, `human.claim`; `human.read` for the snapshot read
the checks cite). Message text never goes into the run log: lines say where a message is, not
what it says, so untrusted text reaches nothing but human_evidence.json.

Rewritten from abhinav/messy-input 8fa5e49 around Sid's pinned postmortem subset
(docs/plans/abhinav-human-evidence.md lists the differences).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from evidence import config, sie
from evidence.human.attach import (
    MANIFEST,
    THREAD_SUFFIXES,
    iso_z,
    load_manifest,
    parse_iso,
    runs_root,
    sha256_bytes,
)
from evidence.human.checks import Snapshot, check_claim
from evidence.human.claims import TextUnit, extract_claims
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

OUTPUT = "human_evidence.json"
SCHEMA_PATH = Path(__file__).with_name("human_evidence.schema.json")
SCHEMA_VERSION = "0.1-draft"
PRODUCER = "evidence.human"
STAGE = "human_extract"  # fallback.human_extract


def _thread_files(folder: Path) -> list[tuple[Path, dict[str, Any] | None]]:
    """(file, manifest entry or None) for every thread: attached ones first, then any .jsonl
    dropped in without `attach` (the red team plants files that way)."""
    if not folder.is_dir():
        return []
    manifest = load_manifest(folder)
    entries = [e for e in manifest.get("files", []) if e.get("kind") == "thread"]
    out = [(folder / e["name"], e) for e in entries if (folder / e["name"]).is_file()]
    named = {p.name for p, _ in out}
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in THREAD_SUFFIXES and path.name not in named | {MANIFEST}:
            out.append((path, None))
    return out


def find_human_dir(incident_path: Path, incident_id: str) -> Path | None:
    """The incident's human/ folder if it holds a thread: next to incident.json when that sits in
    runs/<incident_id>/ (e2e and the eval), else runs/<incident_id>/human/."""
    candidates = []
    if incident_path.resolve().parent.name == incident_id:
        candidates.append(incident_path.resolve().parent / "human")
    candidates.append(runs_root() / incident_id / "human")
    return next((d for d in candidates if _thread_files(d)), None)


def _zone(name: str | None) -> ZoneInfo | None:
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _read_thread(
    path: Path, entry: dict[str, Any] | None, warnings: list[str]
) -> tuple[dict[str, Any], list[tuple[TextUnit, dict[str, Any]]]]:
    """(inputs row, [(unit, message meta)]). Bad lines are skipped with a warning."""
    data = path.read_bytes()
    sha = sha256_bytes(data)
    if entry is not None and entry.get("sha256") != sha:
        warnings.append(f"{path.name}: changed since it was attached (sha256 differs)")
    tz = _zone((entry or {}).get("tz"))
    units = []
    for n, raw in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
        if not raw.strip():
            continue
        where = f"{path.name} line {n}"
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            warnings.append(f"{where}: not JSON; skipped")
            continue
        if not isinstance(row, dict):
            warnings.append(f"{where}: not a JSON object; skipped")
            continue
        missing = [k for k in ("ts", "text") if not isinstance(row.get(k), str)]
        if missing:
            warnings.append(f"{where}: missing {missing[0]!r}; skipped")
            continue
        try:
            ts = parse_iso(row["ts"])
        except ValueError as exc:
            reason = "has no time zone" if "time zone" in str(exc) else "is not ISO 8601"
            warnings.append(f"{where}: timestamp {reason}; skipped")
            continue
        unit = TextUnit(text=row["text"], file=path.name, line=n, ts=ts, tz=tz or ts.tzinfo)
        meta = {
            "author": row.get("author") if isinstance(row.get("author"), str) else None,
            "room": row.get("channel") if isinstance(row.get("channel"), str) else None,
        }
        units.append((unit, meta))
    inputs = {
        "file": path.name,
        "sha256": sha,
        "bytes": len(data),
        "messages": len(units),
        "manifest": entry is not None,
    }
    return inputs, units


class _Log:
    """One run-log line per id, in the evidence step's run log (or ids only with no run log)."""

    def __init__(self, runlog: Path | None, run_id: str, incident_id: str):
        self.runlog, self.run_id, self.incident_id = runlog, run_id, incident_id

    def line(self, component: str, tool: str, summary: str, args: dict[str, Any]) -> str:
        evidence_id = new_id("ev")
        if self.runlog is not None:
            append_runlog(
                self.runlog,
                run_id=self.run_id,
                incident_id=self.incident_id,
                component=component,
                tier="0",
                model=None,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0,
                latency_ms=0.0,
                tool=tool,
                args_digest=args_digest(args),
                ok=True,
                result_summary=summary[:300],
                evidence_id=evidence_id,
            )
        return evidence_id


def validate(doc: dict[str, Any]) -> list[str]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = Draft202012Validator(schema).iter_errors(doc)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors]


def build(
    incident_path: Path,
    run_dir: Path,
    *,
    run_id: str,
    evidence_doc: dict[str, Any],
    human_dir: Path,
    write_runlog: bool = True,
) -> dict[str, Any]:
    """Write <run_dir>/human_evidence.json and return it."""
    config.load_dotenv()
    incident = json.loads(Path(incident_path).read_text(encoding="utf-8"))
    iid = incident["incident_id"]
    st = config.settings()
    use_sie = st.sie_on and st.job_enabled("extract") and sie.available()
    runlog = run_dir / "runlog.jsonl" if write_runlog else None
    log = _Log(runlog, run_id, iid)
    sie.set_run_context(str(runlog) if runlog else None, run_id, iid)

    warnings: list[str] = []
    inputs, units = [], []
    for path, entry in _thread_files(human_dir):
        row, found = _read_thread(path, entry, warnings)
        inputs.append(row)
        units.extend(found)

    read_id = log.line(
        "human.read",
        "read.incident",
        f"incident snapshot for human claim checks: {len(incident.get('metrics') or [])} "
        f"service metrics, {len(incident.get('pods') or [])} pods, "
        f"{len(incident.get('alerts') or [])} alerts, "
        f"{len(incident.get('recent_commits') or [])} commits",
        {"incident_id": iid},
    )
    message_ids = {}
    for unit, _meta in units:
        message_ids[(unit.file, unit.line)] = log.line(
            "human.message",
            "read.thread",
            f"{unit.file} line {unit.line}: message ({len(unit.text)} chars)",
            {"file": unit.file, "line": unit.line},
        )

    claims, fallback = extract_claims([u for u, _ in units], use_sie=use_sie)
    if fallback:
        sie.log_fallback(STAGE, fallback)
    snap = Snapshot(incident, evidence_doc, read_id)
    out_claims, by_message = [], {}
    for claim in claims:
        check = check_claim(claim, snap)
        evidence_id = log.line(
            "human.claim",
            f"check.{claim.kind}",
            f"{claim.file} line {claim.line}: {claim.kind} {claim.service or '-'}: {check.status}",
            {"file": claim.file, "line": claim.line, "char_start": claim.char_start},
        )
        by_message.setdefault((claim.file, claim.line), []).append(evidence_id)
        out_claims.append(
            {
                "evidence_id": evidence_id,
                "kind": claim.kind,
                "service": claim.service,
                "service_text": claim.service_text,
                "quote": claim.quote,
                "said_at": claim.said_at,
                "time_start": claim.time_start,
                "time_end": claim.time_end,
                "time_text": claim.time_text,
                "metric": claim.metric,
                "value": claim.value,
                "extractor": claim.extractor,
                "confidence": claim.confidence,
                "source": {
                    "file": claim.file,
                    "offset_or_segment": claim.line,
                    "char_start": claim.char_start,
                    "char_end": claim.char_end,
                },
                "check": check.to_dict(),
            }
        )
    timeline = [
        {
            "ts": iso_z(unit.ts),
            "source": "human",
            "channel": "chat",
            "room": meta["room"],
            "author": meta["author"],
            "text": unit.text,
            "evidence_id": message_ids[(unit.file, unit.line)],
            "claim_ids": by_message.get((unit.file, unit.line), []),
        }
        for unit, meta in sorted(units, key=lambda um: um[0].ts)
    ]
    doc = {
        "schema_version": SCHEMA_VERSION,
        "incident_id": iid,
        "run_id": run_id,
        "created_at": iso_z(datetime.now(UTC)),
        "producer": PRODUCER,
        "sie": "on" if use_sie else "off",
        "inputs": inputs,
        "timeline": timeline,
        "claims": out_claims,
        "warnings": warnings,
    }
    errors = validate(doc)
    if errors:
        raise ValueError(f"human_evidence.json fails its schema: {errors[0]}")
    out = run_dir / OUTPUT
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    return doc


def run_for_run_dir(incident_path: Path, run_dir: Path) -> Path | None:
    """`python -m evidence.human run`: the same step for a run whose evidence.json exists."""
    evidence_doc = json.loads((run_dir / "evidence.json").read_text(encoding="utf-8"))
    folder = find_human_dir(Path(incident_path), evidence_doc["incident_id"])
    if folder is None:
        return None
    build(
        incident_path,
        run_dir,
        run_id=evidence_doc["run_id"],
        evidence_doc=evidence_doc,
        human_dir=folder,
    )
    return run_dir / OUTPUT
