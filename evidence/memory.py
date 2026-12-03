"""Incident memory: similar past (train) incidents and how they resolved.

The index is built offline by evidence.calibrate from TRAIN history samples only and saved to
.cache/evidence/memory.json (never committed). Each entry keeps an opaque id, a signature text
(rule facts + top templates, no names of faults or variants), the cause label and the target
service. Lookup is BM25 over signatures, re-scored with bge-m3 cosine when SIE is on.

The pipeline reports hits in extra.similar_incidents; the agent may cite them as "seen before".

Runtime incidents: the report (postmortem/) hands each finished report.json to
add_incident(report_json), which upserts one entry by incident_id into a separate store,
.cache/evidence/memory-incidents.json (never committed, never rewritten by calibrate).
lookup() does NOT read that store yet: during a held-out eval, one run's report must not help
the next run. Reports that queued in runs/memory_pending.jsonl before this API existed load
with `make evidence-memory-load` (load_pending; idempotent, leaves the queue file alone).
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from evidence import sie
from evidence.config import REPO_ROOT
from evidence.search import BM25
from evidence.text import clip

MEMORY_PATH = REPO_ROOT / ".cache" / "evidence" / "memory.json"
INCIDENTS_PATH = REPO_ROOT / ".cache" / "evidence" / "memory-incidents.json"
PENDING_PATH = REPO_ROOT / "runs" / "memory_pending.jsonl"
SIGNATURE_CHARS = 1000
_INCIDENT_ID = re.compile(r"^inc-[0-9a-f]{12}$")
MIN_BM25 = 1.0


@cache
def _load(path: Path = MEMORY_PATH) -> tuple[list[dict[str, Any]], BM25 | None]:
    if not path.is_file():
        return [], None
    entries = json.loads(path.read_text(encoding="utf-8")).get("entries") or []
    return entries, BM25([e["signature"] for e in entries]) if entries else None


def save(entries: list[dict[str, Any]], path: Path = MEMORY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entries": entries}, indent=1) + "\n", encoding="utf-8")
    _load.cache_clear()


def lookup(signature: str, k: int = 3, use_sie: bool = False) -> list[dict[str, Any]]:
    entries, bm = _load()
    if not entries or bm is None or not signature.strip():
        return []
    scores = bm.scores(signature)
    order = sorted(range(len(entries)), key=lambda i: -scores[i])[: max(k * 4, 10)]
    order = [i for i in order if scores[i] >= MIN_BM25]
    method = "bm25"
    if use_sie and order:
        try:
            vecs = sie.encode(
                "embed",
                [signature] + [entries[i]["signature"] for i in order],
                output_types=["dense"],
            )
            q = vecs[0].get("dense") or []
            cos = []
            for v in vecs[1:]:
                d = v.get("dense") or []
                na = math.sqrt(sum(x * x for x in q)) * math.sqrt(sum(x * x for x in d))
                cos.append(sum(x * y for x, y in zip(q, d, strict=False)) / na if na else 0.0)
            by_id = dict(zip(order, cos, strict=True))
            order = sorted(order, key=lambda i: -by_id[i])
            scores = by_id
            method = "bm25+dense"
        except sie.SieError as exc:
            sie.log_fallback("memory", f"dense re-score failed, BM25 only: {exc}")
    return [
        {
            "memory_id": entries[i]["id"],
            "cause": entries[i]["cause"],
            "service": entries[i].get("service"),
            "score": round(float(scores[i]), 4),
            "method": method,
        }
        for i in order[:k]
    ]


# --- runtime incidents from the report (request row 88) ---------------------------------------


def _write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=1) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def entry_from_report(report: Any) -> dict[str, Any]:
    """One memory entry from a report.json dict (contracts/report.schema.json). Keeps only the
    opaque incident id, the top cause label, the outcome and a short signature of the report's
    own sentences. ValueError if the document has no valid incident_id."""
    if not isinstance(report, dict):
        raise ValueError("report_json must be a dict")
    iid = report.get("incident_id")
    if not isinstance(iid, str) or not _INCIDENT_ID.match(iid):
        raise ValueError(f"report_json has no valid incident_id: {str(iid)[:40]!r}")
    fields = (report.get("verdict") or {}).get("fields") or {}
    causes = [c for c in fields.get("causes") or [] if isinstance(c, dict)]
    top = max(causes, key=lambda c: float(c.get("score") or 0), default={})
    texts = [
        s.get("text", "")
        for part in ("summary", "impact")
        for s in report.get(part) or []
        if isinstance(s, dict)
    ]
    texts += [
        s.get("text", "")
        for s in (report.get("root_cause") or {}).get("facts") or []
        if isinstance(s, dict)
    ]
    return {
        "id": iid,
        "signature": clip(" ".join(t for t in texts if isinstance(t, str)), SIGNATURE_CHARS),
        "cause": str(top.get("cause_label") or "unknown"),
        "service": None,
        "outcome": fields.get("outcome"),
    }


def add_incident(report_json: dict[str, Any], *, path: Path | None = None) -> str:
    """Store one finished report (upsert by incident_id). Returns the incident id.
    The API postmortem/memory.py calls (`evidence.memory:add_incident`)."""
    entry = entry_from_report(report_json)
    path = path or INCIDENTS_PATH
    entries: list[dict[str, Any]] = []
    if path.is_file():
        entries = json.loads(path.read_text(encoding="utf-8")).get("entries") or []
    for i, old in enumerate(entries):
        if old.get("id") == entry["id"]:
            entries[i] = entry
            break
    else:
        entries.append(entry)
    _write_json(path, {"entries": entries})
    return entry["id"]


def load_pending(path: Path | None = None, *, store: Path | None = None) -> dict[str, int]:
    """Load every report queued in runs/memory_pending.jsonl. Upserts, so running it again is
    harmless; the queue file belongs to the report and is left as it is."""
    path = path or PENDING_PATH
    counts = {"loaded": 0, "skipped": 0}
    if not path.is_file():
        return counts
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            add_incident(json.loads(raw), path=store)
            counts["loaded"] += 1
        except ValueError:  # also json.JSONDecodeError
            counts["skipped"] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="python -m evidence.memory")
    ap.add_argument("cmd", choices=["load-pending"])
    ap.add_argument("--queue", type=Path, default=PENDING_PATH)
    args = ap.parse_args(argv)
    counts = load_pending(args.queue)
    print(f"memory: loaded {counts['loaded']}, skipped {counts['skipped']} from {args.queue}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
