"""runs/<incident_id>/human/ -> runs/<incident_id>/human_evidence.json.

1. Load the manifest (``attach``). 2. Thread messages become text units. 3. With SIE on, voice
notes are transcribed and screenshots read (derived files in ``human_derived/``), adding units.
4. Claims are extracted (GLiNER2 via SIE, or rules when ``VERDICT_SIE=off``). 5. Every claim is
checked against telemetry. 6. A timeline merges human claims with the incident's alerts.
7. The result is validated against contracts/human_evidence.schema.json and written atomically.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator, FormatChecker

from evidence.human.attach import (
    REPO_ROOT,
    check_incident_id,
    iso_z,
    load_manifest,
    parse_iso,
    runs_root,
)
from evidence.human.checks import CheckContext, CheckResult, check_claim
from evidence.human.claims import Claim, TextUnit, gliner_extract, rules_extract
from evidence.human.screenshot import read_screenshot
from evidence.human.sie import (
    SieCallError,
    SieGateway,
    SieUnavailable,
    default_gateway,
    sie_enabled,
)
from evidence.human.telemetry import Kube, LiveKube, LiveProm, Prom, load_incident
from evidence.human.transcribe import transcribe
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

SCHEMA_VERSION = "0.1"
SCHEMA_PATH = REPO_ROOT / "contracts" / "human_evidence.schema.json"
OUTPUT = "human_evidence.json"
DERIVED = "human_derived"
DEFAULT_WINDOW_LEAD = timedelta(minutes=30)
TIMELINE_TEXT_MAX = 500


class PipelineError(RuntimeError):
    """The incident folder can't be processed (nothing attached, bad output)."""


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_human_evidence(doc: dict[str, Any]) -> list[str]:
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in sorted(_validator().iter_errors(doc), key=lambda e: list(e.absolute_path))
    ]


def _tz(name: str | None, warnings: list[str]) -> ZoneInfo:
    name = name or os.environ.get("VERDICT_HUMAN_TZ") or "UTC"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        warnings.append(f"unknown time zone {name!r}; using UTC")
        return ZoneInfo("UTC")


def _thread_units(
    path: Path, entry: dict[str, Any], warnings: list[str]
) -> tuple[list[TextUnit], dict[int, str]]:
    tz = _tz(entry.get("tz"), warnings)
    units, authors = [], {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw)
            text, ts = str(msg["text"]), parse_iso(str(msg["ts"]))
        except (ValueError, KeyError, TypeError) as exc:
            warnings.append(f"{entry['name']} line {n} skipped: {type(exc).__name__}")
            continue
        authors[n] = str(msg.get("author") or "someone")
        units.append(TextUnit(text=text, file=entry["name"], ts=ts, tz=tz, locator={"line": n}))
    return units, authors


def _audio_units(
    gw: SieGateway, path: Path, entry: dict[str, Any], out: Path, warnings: list[str]
) -> tuple[list[TextUnit], dict[str, Any] | None]:
    try:
        transcript = transcribe(gw, path, entry, out)
    except (SieCallError, SieUnavailable) as exc:
        warnings.append(f"{entry['name']}: transcription failed: {exc}"[:300])
        return [], None
    tz = _tz(entry.get("tz"), warnings)
    start = parse_iso(entry["recorded_at"])
    units = [
        TextUnit(
            text=seg["text"],
            file=entry["name"],
            ts=start + timedelta(seconds=seg["start_s"]),
            tz=tz,
            locator={"segment": i, "start_s": seg["start_s"], "end_s": seg["end_s"]},
            evidence_ids=(transcript["evidence_id"],),
        )
        for i, seg in enumerate(transcript["segments"])
    ]
    return units, transcript


def _image_units(
    gw: SieGateway, path: Path, entry: dict[str, Any], n: int, out: Path, warnings: list[str]
) -> tuple[list[TextUnit], dict[str, Any]]:
    shot = read_screenshot(gw, path, entry, n, out)
    errors = [f["error"] for f in shot["fields"].values() if f["error"]]
    if shot["ocr_error"]:
        errors.append(shot["ocr_error"])
    if errors:
        warnings.append(f"{entry['name']}: {len(errors)} image call(s) failed: {errors[0]}"[:300])
    tz = _tz(entry.get("tz"), warnings)
    ts = parse_iso(entry["recorded_at"])
    units = [
        TextUnit(
            text=field["answer"],
            file=entry["name"],
            ts=ts,
            tz=tz,
            locator={"field": name},
            evidence_ids=(field["evidence_id"],) if field["evidence_id"] else (),
        )
        for name, field in shot["fields"].items()
        if field["answer"]
    ]
    return units, shot


def _window(incident: dict[str, Any] | None, units: list[TextUnit], now: datetime):
    if incident and incident.get("window"):
        return parse_iso(incident["window"]["start"]), parse_iso(incident["window"]["end"])
    stamps = [u.ts for u in units] or [now]
    return min(stamps) - DEFAULT_WINDOW_LEAD, max(stamps)


def _timeline(
    claims: list[Claim],
    results: dict[str, CheckResult],
    authors: dict[tuple[str, int], str],
    manifest: dict[str, Any],
    incident: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    by_name = {f["name"]: f for f in manifest["files"]}
    entries = []
    for claim in claims:
        loc = claim.source["offset_or_segment"]
        file = claim.source["file"]
        who = authors.get((file, loc.get("line", -1))) or by_name.get(file, {}).get("author")
        where = "" if "line" in loc else f" ({file})"
        result = results.get(claim.claim_id)
        entries.append(
            {
                "ts": claim.said_at,
                "source": "human",
                "text": f"{who or 'someone'}{where}: {claim.quote}"[:TIMELINE_TEXT_MAX],
                "evidence_id": claim.evidence_ids[-1] if claim.evidence_ids else None,
                "claim_id": claim.claim_id,
                "result": result.result if result else None,
            }
        )
    for alert in (incident or {}).get("alerts", []):
        if not alert.get("starts_at"):
            continue
        labels = alert.get("labels") or {}
        what = labels.get("service") or labels.get("pod") or labels.get("namespace") or ""
        entries.append(
            {
                "ts": iso_z(parse_iso(alert["starts_at"])),
                "source": "alert",
                "text": f"{alert.get('name')} firing{(' on ' + what) if what else ''}"[:500],
                "evidence_id": None,
                "claim_id": None,
                "result": None,
            }
        )
    return sorted(entries, key=lambda e: (e["ts"], e["source"] != "alert"))


def _check_logger(runlog: Path, run_id: str, incident_id: str, totals: dict[str, float]):
    def log(
        tool: str, args: dict[str, Any], ok: bool, summary: str, latency_ms: float = 0.0
    ) -> str:
        evidence_id = new_id("ev")
        append_runlog(
            runlog,
            run_id=run_id,
            incident_id=incident_id,
            component="human.check",
            tier="0",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
            tool=tool,
            args_digest=args_digest(args),
            ok=ok,
            result_summary=summary[:300],
            evidence_id=evidence_id,
        )
        totals["calls"] += 1
        totals["latency_ms"] += latency_ms
        totals["failures"] += 0 if ok else 1
        return evidence_id

    return log


def _write(folder: Path, doc: dict[str, Any]) -> Path:
    target = folder / OUTPUT
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def run(
    incident_id: str,
    *,
    runs_dir: Path | None = None,
    gateway: SieGateway | None = None,
    prom: Prom | None = None,
    kube: Kube | None = None,
    now: datetime | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Build, validate and write ``human_evidence.json``; returns the document."""
    folder = (runs_dir or runs_root()) / check_incident_id(incident_id)
    human = folder / "human"
    manifest = load_manifest(human)
    if not manifest["files"]:
        raise PipelineError(
            f"nothing attached for {incident_id}; run `python -m evidence.human attach` first"
        )
    now = now or datetime.now(UTC)
    run_id = new_id("run")
    runlog = folder / "runlog.jsonl"
    on = sie_enabled()
    gw = None
    if on:
        cache = cache_dir or Path(
            os.environ.get("VERDICT_SIE_CACHE", runs_root() / "_cache" / "sie")
        )
        base = gateway or default_gateway(incident_id, run_id, runlog=runlog, cache_dir=cache)
        gw = replace(base, run_id=run_id, incident_id=incident_id, runlog=runlog, _stats={})
    warnings: list[str] = [] if on else ["VERDICT_SIE=off: audio and images skipped, rules only"]
    derived = folder / DERIVED
    units: list[TextUnit] = []
    authors: dict[tuple[str, int], str] = {}
    inputs, artifacts = [], []
    n_image = 0
    for entry in manifest["files"]:
        path = human / entry["name"]
        used = False
        if entry["kind"] == "thread":
            thread_units, thread_authors = _thread_units(path, entry, warnings)
            units += thread_units
            authors |= {(entry["name"], n): a for n, a in thread_authors.items()}
            used = True
        elif on and gw is not None and entry["kind"] == "audio":
            audio_units, transcript = _audio_units(gw, path, entry, derived, warnings)
            units += audio_units
            if transcript:
                used = True
                artifacts.append(
                    {
                        "file": entry["name"],
                        "artifact": f"{DERIVED}/transcript_{path.stem}.json",
                        "evidence_ids": [transcript["evidence_id"]],
                    }
                )
        elif on and gw is not None and entry["kind"] == "image":
            n_image += 1
            image_units, shot = _image_units(gw, path, entry, n_image, derived, warnings)
            units += image_units
            used = bool(shot["evidence_ids"])
            artifacts.append(
                {
                    "file": entry["name"],
                    "artifact": f"{DERIVED}/screenshot_{n_image}.json",
                    "evidence_ids": shot["evidence_ids"],
                }
            )
        inputs.append(
            {
                "name": entry["name"],
                "kind": entry["kind"],
                "sha256": entry["sha256"],
                "recorded_at": entry["recorded_at"],
                "author": entry.get("author"),
                "tz": entry.get("tz"),
                "used": used,
            }
        )
    claims = gliner_extract(gw, units) if on and gw is not None else rules_extract(units)
    incident = load_incident(folder / "incident.json")
    if incident is None:
        warnings.append("no incident.json: suspected-cause commits and alert onsets unavailable")
    check_totals = {"calls": 0, "cache_hits": 0, "failures": 0, "cost_usd": 0.0, "latency_ms": 0.0}
    ctx = CheckContext(
        prom=prom or LiveProm(),
        kube=kube or LiveKube(),
        incident=incident,
        window=_window(incident, units, now),
        log=_check_logger(runlog, run_id, incident_id, check_totals),
    )
    results = {c.claim_id: check_claim(c, ctx) for c in claims}
    costs = dict(gw.stats()) if gw is not None else {}
    costs["human.check"] = {
        k: round(v, 3) if isinstance(v, float) else v for k, v in check_totals.items()
    }
    doc = {
        "schema_version": SCHEMA_VERSION,
        "incident_id": incident_id,
        "run_id": run_id,
        "generated_at": iso_z(now),
        "sie": "on" if on else "off",
        "inputs": inputs,
        "artifacts": artifacts,
        "claims": [c.to_dict() for c in claims],
        "checks": [results[c.claim_id].to_dict() for c in claims],
        "timeline": _timeline(claims, results, authors, manifest, incident),
        "costs": costs,
        "warnings": warnings,
    }
    errors = validate_human_evidence(doc)
    if errors:
        (folder / "human_evidence.invalid.json").write_text(json.dumps(doc, indent=2, default=str))
        raise PipelineError(f"human_evidence.json failed its schema: {errors[:5]}")
    _write(folder, doc)
    return doc
