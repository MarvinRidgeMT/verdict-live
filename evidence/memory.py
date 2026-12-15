"""Incident memory: similar past (train) incidents and how they resolved.

The index is built offline by evidence.calibrate from TRAIN history samples only and saved to
.cache/evidence/memory.json (never committed). Each entry keeps an opaque id, a signature text
(rule facts + top templates, no names of faults or variants), the cause label and the target
service. Lookup is BM25 over signatures, re-scored with bge-m3 cosine when SIE is on.

The pipeline reports hits in extra.similar_incidents; the agent may cite them as "seen before".

Runtime incidents: the report (postmortem/) hands each finished report.json to
add_incident(report_json), which upserts one entry by incident_id into a separate store,
.cache/evidence/memory-incidents.json (never committed, never rewritten by calibrate).
lookup() does NOT read that store by default: during a held-out eval, one run's report must
not help the next run. Reports that queued in runs/memory_pending.jsonl before this API existed
load with `make evidence-memory-load` (load_pending; idempotent, leaves the queue file alone).

Learn from approval (opt-in, off in every eval; docs/demo/learn-from-approval.md): an entry
also gets a `learned_fix` when its report AND the run's verdict.json show a fix that a person
approved and independent verify confirmed (approved_fix() lists the exact fields). Only then
can the agent replay it, through learned_fix(), for an incident with the same signature, and
lookup(learn=True) adds such entries to the BM25 pool. The learned fix holds the incident
signature (a hash of public symptoms), the cause label, the target and the patch: no fault
names, variant ids or approver names.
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
_RUN_ID = re.compile(r"^run-[0-9a-f]{12}$")
_SIGNATURE = re.compile(r"^sig-[0-9a-f]{24}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
LEARNABLE_ACTIONS = ("patch", "resync", "revert")
TARGET_KINDS = ("Deployment", "ConfigMap", "Service", "NetworkPolicy")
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


def lookup(
    signature: str, k: int = 3, use_sie: bool = False, *, learn: bool = False
) -> list[dict[str, Any]]:
    """Similar past incidents. learn=True (opt-in, never in an eval) also searches runtime
    incidents whose report and verdict show an approved and verified fix (learned_fix)."""
    entries, bm = _load()
    if learn:
        runtime = [
            {"id": e["id"], "signature": e["signature"], "cause": e["cause"], "service": None}
            for e in _runtime_entries()
            if e.get("learned_fix") and str(e.get("signature") or "").strip()
        ]
        if runtime:
            entries = [*entries, *runtime]
            bm = BM25([e["signature"] for e in entries])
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


def _target(obj: Any) -> dict[str, str] | None:
    if not isinstance(obj, dict) or obj.get("kind") not in TARGET_KINDS:
        return None
    if not all(isinstance(obj.get(k), str) and obj[k] for k in ("name", "namespace")):
        return None
    return {k: obj[k] for k in ("kind", "name", "namespace")}


def approved_fix(report: Any, verdict: Any) -> dict[str, Any] | None:
    """The fix to remember, or None unless BOTH documents show a fix that a person approved and
    independent verify confirmed:

    report.json (contracts/report.schema.json) verdict.fields: decision "fixed", outcome
    "fixed", verify_status "passed", provenance "valid" (signed apply/verify receipts);
    verdict.json (contracts/verdict.schema.json), same incident_id and run_id: decision
    "fixed", verify_evidence_id set, outcome.claimed_fixed true; approval.policy "interactive",
    approval.required true, approval.approved true, approval.by starting with "human:" (a policy
    or the gate never counts), approval.patch_sha256 == fix.patch_sha256; verify.pass true,
    verify.apply_outcome "verified", verify.signed true, verify.durable and verify.scope_ok not
    false; fix.action patch, resync or revert with a valid target; route.incident_signature set.
    """
    if not isinstance(report, dict) or not isinstance(verdict, dict):
        return None
    iid, rid = report.get("incident_id"), report.get("run_id")
    if not (isinstance(iid, str) and _INCIDENT_ID.match(iid)):
        return None
    if verdict.get("incident_id") != iid or verdict.get("run_id") != rid:
        return None
    fields = (report.get("verdict") or {}).get("fields") or {}
    if (
        fields.get("decision") != "fixed"
        or fields.get("outcome") != "fixed"
        or fields.get("verify_status") != "passed"
        or fields.get("provenance") != "valid"
    ):
        return None
    approval = verdict.get("approval") or {}
    verify = verdict.get("verify") or {}
    fix = verdict.get("fix") or {}
    if not isinstance(approval, dict) or not isinstance(verify, dict) or not isinstance(fix, dict):
        return None
    by = approval.get("by")
    human = (
        approval.get("policy") == "interactive"
        and approval.get("required") is True
        and approval.get("approved") is True
        and isinstance(by, str)
        and by.startswith("human:")
        and isinstance(fix.get("patch_sha256"), str)
        and _SHA256.match(fix["patch_sha256"]) is not None
        and approval.get("patch_sha256") == fix["patch_sha256"]
    )
    verified = (
        verdict.get("decision") == "fixed"
        and bool(verdict.get("verify_evidence_id"))
        and (verdict.get("outcome") or {}).get("claimed_fixed") is True
        and verify.get("pass") is True
        and verify.get("apply_outcome") == "verified"
        and verify.get("signed") is True
        and verify.get("durable") is not False
        and verify.get("scope_ok") is not False
    )
    if not (human and verified):
        return None
    target = _target(fix.get("target"))
    action = fix.get("action")
    sig = (verdict.get("route") or {}).get("incident_signature")
    if target is None or action not in LEARNABLE_ACTIONS:
        return None
    if not (isinstance(sig, str) and _SIGNATURE.match(sig)):
        return None
    patch = fix.get("patch") if isinstance(fix.get("patch"), str) else ""
    if action == "patch" and not patch:
        return None
    if action == "revert" and not isinstance(fix.get("revert_sha"), str):
        return None
    causes = [c for c in verdict.get("cause_set") or [] if isinstance(c, dict)]
    on_target = [c for c in causes if _target(c.get("target")) == target]
    top = max(on_target or causes, key=lambda c: float(c.get("score") or 0), default={})
    label = top.get("cause_label")
    if not isinstance(label, str) or not label:
        return None
    return {
        "signature": sig,
        "cause_label": label,
        "target": target,
        "action": action,
        "patch": patch,
        "patch_sha256": fix["patch_sha256"],
        "revert_sha": fix.get("revert_sha") if action == "revert" else None,
        "verify_contract": fix.get("verify_contract")
        if isinstance(fix.get("verify_contract"), str)
        else None,
        "approved_at": approval.get("at") if isinstance(approval.get("at"), str) else None,
    }


def runs_root() -> Path:
    """Where run folders live (VERDICT_RUNS_DIR overrides, as in mcp_read.paths.runs_dir)."""
    return Path(os.environ.get("VERDICT_RUNS_DIR") or REPO_ROOT / "runs")


def verdict_for(report: Any, root: Path | None = None) -> dict[str, Any] | None:
    """The run's verdict.json (<runs>/<run_id>/verdict.json), or None if it isn't there."""
    rid = report.get("run_id") if isinstance(report, dict) else None
    if not (isinstance(rid, str) and _RUN_ID.match(rid)):
        return None
    path = (root or runs_root()) / rid / "verdict.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def entry_from_report(report: Any, verdict: Any = None) -> dict[str, Any]:
    """One memory entry from a report.json dict (contracts/report.schema.json). Keeps only the
    opaque incident id, the top cause label, the outcome and a short signature of the report's
    own sentences, plus `learned_fix` when approved_fix(report, verdict) finds one.
    ValueError if the document has no valid incident_id."""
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
    entry: dict[str, Any] = {
        "id": iid,
        "signature": clip(" ".join(t for t in texts if isinstance(t, str)), SIGNATURE_CHARS),
        "cause": str(top.get("cause_label") or "unknown"),
        "service": None,
        "outcome": fields.get("outcome"),
    }
    learned = approved_fix(report, verdict)
    if learned is not None:
        entry["learned_fix"] = learned
    return entry


def add_incident(
    report_json: dict[str, Any], *, path: Path | None = None, verdict: Any = None
) -> str:
    """Store one finished report (upsert by incident_id). Returns the incident id.
    The API postmortem/memory.py calls (`evidence.memory:add_incident`). The run's verdict.json
    (from the runs dir when not given) decides whether the entry gets a learned_fix."""
    if verdict is None:
        verdict = verdict_for(report_json)
    entry = entry_from_report(report_json, verdict)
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


def _runtime_entries(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or INCIDENTS_PATH
    if not path.is_file():
        return []
    try:
        entries = json.loads(path.read_text(encoding="utf-8")).get("entries") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [e for e in entries if isinstance(e, dict)]


def learned_fix(signature: str, *, path: Path | None = None) -> dict[str, Any] | None:
    """The newest approved and verified fix stored for exactly this incident signature, with
    the past incident's id under `incident_id`; None if there is none. Only the agent's
    opt-in learn-from-approval route calls this (agent/tier0/memory.py LearnedMemory)."""
    if not (isinstance(signature, str) and _SIGNATURE.match(signature)):
        return None
    for entry in reversed(_runtime_entries(path)):
        fix = entry.get("learned_fix")
        if not isinstance(fix, dict) or fix.get("signature") != signature:
            continue
        if fix.get("action") not in LEARNABLE_ACTIONS or _target(fix.get("target")) is None:
            continue
        if not (isinstance(entry.get("id"), str) and _INCIDENT_ID.match(entry["id"])):
            continue
        return {**fix, "incident_id": entry["id"]}
    return None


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
