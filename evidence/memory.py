"""Incident memory: similar past (train) incidents and how they resolved.

The index is built offline by evidence.calibrate from TRAIN history samples only and saved to
.cache/evidence/memory.json (never committed). Each entry keeps an opaque id, a signature text
(rule facts + top templates, no names of faults or variants), the cause label and the target
service. Lookup is BM25 over signatures, re-scored with bge-m3 cosine when SIE is on.

The pipeline reports hits in extra.similar_incidents; the agent may cite them as "seen before".
"""

from __future__ import annotations

import json
import math
from functools import cache
from pathlib import Path
from typing import Any

from evidence import sie
from evidence.config import REPO_ROOT
from evidence.search import BM25

MEMORY_PATH = REPO_ROOT / ".cache" / "evidence" / "memory.json"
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
        except sie.SieError:
            pass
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
