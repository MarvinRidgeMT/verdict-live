"""Claim payloads: what each evidence id vouches for, for the claim check's number rule.

- A run-log line vouches for its `result_summary`, `extra`, `ts` and its own names
  (`component`, `tool`, `model`, which the timeline shows); never for its token counts, cost
  or latency (those describe the call, not the incident).
- A `report.source` line (tool `read.<doc>`) vouches for the document it read, but only while
  the file still has the sha256 the line recorded.
- A `report.derive` line vouches for its `extra.values` (numbers the report computed), but only
  if `extra.sha256` is the hash of those values: an edited line vouches for nothing.
- evidence.json facts and human_evidence.json entries vouch for themselves under their own id.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any

from postmortem.load import FILES, RunBundle

SOURCE_COMPONENTS = ("report.source", "postmortem.source")
DERIVE_COMPONENT = "report.derive"


def canonical_sha(values: Any) -> str:
    """sha256 of the canonical JSON of `values` (sorted keys, no spaces)."""
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha(bundle: RunBundle, doc: str) -> str | None:
    path = bundle.path(doc)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _line_payload(bundle: RunBundle, line: dict[str, Any]) -> list[Any]:
    extra = line.get("extra") or {}
    if line["component"] in SOURCE_COMPONENTS and (line["tool"] or "").startswith("read."):
        doc = line["tool"].removeprefix("read.")
        data = getattr(bundle, doc, None) if doc in FILES else None
        fresh = data is not None and extra.get("sha256") == file_sha(bundle, doc)
        return [data] if fresh else []
    if line["component"] == DERIVE_COMPONENT:
        values = extra.get("values")
        intact = values is not None and extra.get("sha256") == canonical_sha(values)
        return [values] if intact else []
    entry: dict[str, Any] = {"ts": line["ts"], "result_summary": line["result_summary"]}
    names = {k: line[k] for k in ("component", "tool", "model") if line.get(k)}
    if names:
        entry["names"] = names
    if extra:
        entry["extra"] = extra
    return [entry]


def claim_payloads(bundle: RunBundle) -> dict[str, list[Any]]:
    """evidence id -> payload objects it vouches for (this run's lines and the run's documents)."""
    out: dict[str, list[Any]] = defaultdict(list)
    for line in bundle.runlog:
        out[line["evidence_id"]].extend(_line_payload(bundle, line))
    for fact in (bundle.evidence or {}).get("facts", []):
        if isinstance(fact, dict) and fact.get("evidence_id"):
            out[fact["evidence_id"]].append(fact)
    human = bundle.human or {}
    for entry in [*human.get("timeline", []), *human.get("claims", [])]:
        if isinstance(entry, dict) and entry.get("evidence_id"):
            out[entry["evidence_id"]].append(entry)
    return dict(out)
