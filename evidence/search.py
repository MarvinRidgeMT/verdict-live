"""Runbook search: BM25 always; hybrid (bge-m3 dense + sparse, reciprocal rank fusion, then the
Qwen3 reranker) when SIE is on. Any SIE failure drops back to BM25 for that query.

    hits = search("cartservice OOMKilled exit 137 memory limit", k=3)
    # [{"cause": "memory_limit_too_low", "section": "Symptoms", "path": "runbooks/...", "score",
    #   "text", "method": "hybrid+rerank" | "bm25"}]
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from evidence import sie
from evidence.config import REPO_ROOT
from evidence.text import clip, tokens

RUNBOOKS = REPO_ROOT / "runbooks"
RRF_K = 60
CANDIDATES = 12


@dataclass(frozen=True)
class Chunk:
    cause: str
    title: str
    section: str
    text: str
    path: str


@cache
def corpus(directory: Path = RUNBOOKS) -> tuple[Chunk, ...]:
    out: list[Chunk] = []
    for path in sorted(directory.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        m = re.match(r"^---\ncause: (\S+)\n---\n", raw)
        if not m:
            continue
        cause, body = m.group(1), raw[m.end() :]
        title = (re.search(r"^# (.+)$", body, re.M) or [None, path.stem])[1]
        for sec in re.split(r"^## ", body, flags=re.M)[1:]:
            name, _, text = sec.partition("\n")
            if name.strip() == "References":
                continue
            out.append(
                Chunk(
                    cause,
                    title,
                    name.strip(),
                    f"{title}. {name.strip()}: {text.strip()}",
                    str(path.relative_to(REPO_ROOT)),
                )
            )
    return tuple(out)


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.toks = [tokens(d) for d in docs]
        self.k1, self.b = k1, b
        self.avg = sum(map(len, self.toks)) / max(1, len(self.toks))
        df = Counter(t for doc in self.toks for t in set(doc))
        n = len(self.toks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(doc) for doc in self.toks]

    def scores(self, query: str) -> list[float]:
        q = tokens(query)
        out = []
        for tf, doc in zip(self.tf, self.toks, strict=True):
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += (
                        self.idf[t]
                        * f
                        * (self.k1 + 1)
                        / (f + self.k1 * (1 - self.b + self.b * len(doc) / self.avg))
                    )
            out.append(s)
        return out


@cache
def _bm25() -> BM25:
    return BM25([c.text for c in corpus()])


def _rank(scores: list[float]) -> list[int]:
    return sorted(range(len(scores)), key=lambda i: -scores[i])


def _sparse_dot(a: dict[str, Any], b: dict[str, Any]) -> float:
    av = dict(zip(a.get("indices") or [], a.get("values") or [], strict=False))
    return sum(
        av.get(i, 0.0) * v
        for i, v in zip(b.get("indices") or [], b.get("values") or [], strict=False)
    )


def _dense_cos(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb) if na and nb else 0.0


def _hybrid(query: str, bm25_rank: list[int]) -> tuple[list[int], dict[int, float], str]:
    docs = [c.text for c in corpus()]
    doc_vecs = sie.encode("embed", docs, output_types=["dense", "sparse"], is_query=False)
    qv = sie.encode("embed", [query], output_types=["dense", "sparse"], is_query=True)[0]
    dense = [_dense_cos(qv.get("dense") or [], d.get("dense") or []) for d in doc_vecs]
    sparse = [_sparse_dot(qv.get("sparse") or {}, d.get("sparse") or {}) for d in doc_vecs]
    fused: Counter[int] = Counter()
    for ranking in (bm25_rank, _rank(dense), _rank(sparse)):
        for r, i in enumerate(ranking):
            fused[i] += 1.0 / (RRF_K + r + 1)
    order = [i for i, _ in fused.most_common()]
    cand = order[:CANDIDATES]
    method = "hybrid"
    try:
        reranked = sie.score("rerank", query, [docs[i] for i in cand])
        scores = {cand[e["index"]]: e["score"] for e in reranked if e["index"] < len(cand)}
        cand = sorted(cand, key=lambda i: -scores.get(i, float("-inf")))
        method = "hybrid+rerank"
        return cand + order[CANDIDATES:], scores, method
    except sie.SieError as exc:
        sie.log_fallback("rerank", f"reranker failed, kept hybrid fusion order: {exc}")
        return order, dict(fused), method


def search(query: str, k: int = 3, use_sie: bool | None = None) -> list[dict[str, Any]]:
    chunks = corpus()
    if not chunks or not query.strip():
        return []
    bm = _bm25().scores(query)
    order, scores, method = _rank(bm), dict(enumerate(bm)), "bm25"
    if use_sie is None:
        use_sie = sie.available()
    if use_sie:
        try:
            order, scores, method = _hybrid(query, order)
        except sie.SieError as exc:
            sie.log_fallback("rerank", f"hybrid search failed, BM25 only: {exc}")
    out, seen = [], set()
    for i in order:
        c = chunks[i]
        if (c.cause, c.section) in seen:
            continue
        seen.add((c.cause, c.section))
        out.append(
            {
                "cause": c.cause,
                "section": c.section,
                "path": c.path,
                "score": round(float(scores.get(i, 0.0)), 6),
                "text": clip(c.text, 400),
                "method": method,
            }
        )
        if len(out) >= k:
            break
    return out
