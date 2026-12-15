"""Which written team runbook (runbooks/<cause>.md) a proposed fix follows.

    cite = runbook_cite.cite(proposal, evidence["extra"]["runbook_hits"])
    # {"id": "memory_limit_too_low", "path": "runbooks/memory_limit_too_low.md", "title": ...,
    #  "section": "Fix", "fix_text": ..., "rank": 1, "score": 0.93, "matched_section": "Symptoms",
    #  "method": "hybrid+rerank", "model": "Qwen/Qwen3-Reranker-0.6B",
    #  "top_runbook": {...}, "follows_top_runbook": true, "fix_matches_runbook": true, "flags": []}

The runbook cited is the one for the fix's own cause; its retrieval rank, score and model come
from the evidence pipeline's runbook search (evidence/search.py: bge-m3 + Qwen3 reranker when
SIE is on, BM25 when it is off). When the top retrieved runbook is for another cause, the
citation carries FLAG_NOT_TOP for the human. Advisory only: nothing here changes routing, the
gate or approval.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from agent.config import REPO_ROOT
from agent.types import Proposal

RUNBOOK_DIR = "runbooks"
FIX_SECTION = "Fix"
MAX_FIX_CHARS = 300
FLAG_NOT_TOP = "fix does not follow the top runbook"
FLAG_NOT_DOCUMENTED = "fix differs from the runbook's documented fix"
FLAG_NO_RUNBOOK = "no team runbook for this fix's cause"

# What produced the retrieval score, per evidence.search `method` (evidence/models.yaml ids).
METHOD_MODEL = {
    "hybrid+rerank": "Qwen/Qwen3-Reranker-0.6B",
    "hybrid": "BAAI/bge-m3+bm25 (rrf)",
    "bm25": "bm25",
}

# The documented fix of each runbook (its `## Fix` section), as something a diff can be checked
# against: the object kinds it changes, and words at least one changed line must contain.
# `restore` runbooks also accept a git revert or a resync to Git HEAD. Empty kinds = no fix.
_DEP = ("Deployment",)
DOCUMENTED_FIX: dict[str, tuple[tuple[str, ...], tuple[str, ...], bool]] = {
    "memory_limit_too_low": (_DEP, ("memory",), False),
    "cpu_limit_too_low": (_DEP, ("cpu",), False),
    "unschedulable_resources": (_DEP, ("cpu", "memory"), False),
    "bad_image_tag": (_DEP, ("image",), True),
    "missing_env_var": (_DEP, ("name:", "value"), True),
    "wrong_env_value": (_DEP, ("value",), True),
    "injected_latency": (_DEP, ("delay", "latency", "sleep", "value"), True),
    "probe_misconfigured": (
        _DEP,
        ("probe", "port", "path", "seconds", "threshold", "httpget", "tcpsocket", "exec"),
        True,
    ),
    "rollout_strategy_blocks": (
        _DEP,
        ("paused", "maxsurge", "maxunavailable", "strategy", "progressdeadline"),
        True,
    ),
    "configmap_value_wrong": (("ConfigMap", "Deployment"), (), True),
    "networkpolicy_blocks_dependency": (("NetworkPolicy",), (), True),
    "service_selector_mismatch": (("Service",), (), True),
    "benign_noise": ((), (), False),
}


@dataclass(frozen=True)
class Runbook:
    id: str
    path: str
    title: str
    fix_text: str


@cache
def load(cause: str, repo_root: Path = REPO_ROOT) -> Runbook | None:
    """runbooks/<cause>.md, if it exists and its front matter names that cause."""
    if not re.fullmatch(r"[a-z][a-z0-9_.-]*", cause or ""):
        return None
    path = Path(repo_root) / RUNBOOK_DIR / f"{cause}.md"
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8")
    m = re.match(r"^---\ncause: (\S+)\n---\n", raw)
    if not m or m.group(1) != cause:
        return None
    body = raw[m.end() :]
    title = re.search(r"^# (.+)$", body, re.M)
    fix = re.search(rf"^## {FIX_SECTION}\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return Runbook(
        id=cause,
        path=f"{RUNBOOK_DIR}/{cause}.md",
        title=title.group(1).strip() if title else cause,
        fix_text=" ".join((fix.group(1) if fix else "").split())[:MAX_FIX_CHARS],
    )


def _changed_lines(diff: str) -> list[str]:
    return [
        line[1:].lower()
        for line in diff.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]


def fix_matches(runbook_id: str, proposal: Proposal) -> bool | None:
    """Does the proposal do what the runbook's Fix section says? None = can't tell."""
    rule = DOCUMENTED_FIX.get(runbook_id)
    if rule is None:
        return None
    kinds, words, restore_ok = rule
    if not kinds:
        return False  # the runbook says change nothing
    if proposal.target.get("kind") not in kinds:
        return False
    if proposal.action in ("revert", "resync"):
        return restore_ok
    if proposal.action != "patch":
        return False
    if not words:
        return bool(_changed_lines(proposal.diff))
    changed = _changed_lines(proposal.diff)
    return any(w in line for line in changed for w in words)


def _hit_model(hit: Mapping[str, Any]) -> str:
    return str(hit.get("model") or METHOD_MODEL.get(str(hit.get("method")), "unknown"))


def _score(hit: Mapping[str, Any]) -> float | None:
    s = hit.get("score")
    return round(float(s), 6) if isinstance(s, int | float) else None


def cite(
    proposal: Proposal | None,
    hits: Sequence[Mapping[str, Any]] | None,
    *,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any] | None:
    """The verdict's `runbook` field for this proposal, or None when there is nothing to cite."""
    if proposal is None:
        return None
    hits = [h for h in hits or [] if isinstance(h, Mapping) and h.get("cause")]
    top = hits[0] if hits else None
    own = load(proposal.cause_label, Path(repo_root))
    flags: list[str] = []
    if own is None:
        flags.append(FLAG_NO_RUNBOOK)
        own = load(str(top["cause"]), Path(repo_root)) if top else None
        if own is None:
            return None
    rank = next((i for i, h in enumerate(hits, 1) if h["cause"] == own.id), None)
    hit = hits[rank - 1] if rank else None
    follows_top = None if top is None else top["cause"] == proposal.cause_label
    if follows_top is False:
        flags.append(FLAG_NOT_TOP)
    matches = fix_matches(own.id, proposal) if own.id == proposal.cause_label else False
    if matches is False and FLAG_NO_RUNBOOK not in flags:
        flags.append(FLAG_NOT_DOCUMENTED)
    return {
        "id": own.id,
        "path": own.path,
        "title": own.title,
        "section": FIX_SECTION,
        "fix_text": own.fix_text,
        "rank": rank,
        "score": _score(hit) if hit else None,
        "matched_section": str(hit["section"]) if hit and hit.get("section") else None,
        "method": str(top.get("method") or "unknown") if top else "none",
        "model": _hit_model(top) if top else None,
        "top_runbook": None
        if top is None
        else {
            "id": str(top["cause"]),
            "path": str(top.get("path") or f"{RUNBOOK_DIR}/{top['cause']}.md"),
            "score": _score(top),
        },
        "follows_top_runbook": follows_top,
        "fix_matches_runbook": matches,
        "flags": flags,
    }


def summary_lines(rb: Mapping[str, Any] | None) -> list[str]:
    """Plain-text lines for the terminal approval summary and the console."""
    if not rb:
        return ["Runbook: none cited"]
    score = rb.get("score")
    how = (
        f"rank {rb['rank']}, score {score:.3f} by {rb.get('model')}"
        if rb.get("rank") and isinstance(score, int | float)
        else f"not retrieved ({rb.get('method')})"
    )
    lines = [
        f"Runbook: {rb['path']} §{rb['section']} — {rb['title']} ({how})",
        f"  documented fix: {rb.get('fix_text') or '(none)'}",
        f"  fix matches runbook: {_yes_no(rb.get('fix_matches_runbook'))}",
    ]
    top = rb.get("top_runbook")
    if top and top.get("id") != rb["id"]:
        lines.append(f"  top runbook: {top['path']} (score {top.get('score')})")
    lines += [f"  FLAG: {f}" for f in rb.get("flags") or []]
    return lines


def _yes_no(v: Any) -> str:
    return "unknown" if v is None else ("yes" if v else "no")
