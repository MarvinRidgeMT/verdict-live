"""Summarise an E2E run from its artifacts: cause, fix, verify, tokens, which parts are real."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from integration.config import module_available
from integration.contracts import read_runlog

# Components whose real implementation the report tracks, by config key.
TRACKED = ("receiver_start", "inject", "evidence", "agent", "verify_apply", "verify_run", "score")
MAX_SCORE_KEYS = 6


def _load(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def parts(cfg: dict[str, Any], modes: dict[str, str]) -> dict[str, str]:
    """real | mock | override | missing for each tracked component."""
    out = {}
    for comp in TRACKED:
        if comp in modes:
            out[comp] = modes[comp]
            continue
        module = cfg["components"][comp]["real"].get("module")
        out[comp] = "real" if module is None or module_available(module) else "missing"
    return out


def _scalar_items(doc: dict[str, Any]) -> dict[str, Any]:
    items = {k: v for k, v in doc.items() if isinstance(v, (bool, int, float, str))}
    return dict(list(items.items())[:MAX_SCORE_KEYS])


def collect(result: Any, cfg: dict[str, Any], root: Path) -> dict[str, Any]:
    run_dir, res_dir = result.run_dir, result.results_dir
    incident_dir = result.incident_dir or run_dir  # runs/<incident_id>/: P3's apply, verify
    verdict = _load(run_dir / "verdict.json") or {}
    apply = _load(incident_dir / "apply.json") or {}
    verify = _load(incident_dir / "verify.json") or {}
    score = _load(res_dir / "score.json")
    frontier = [ln for ln in read_runlog(run_dir / "runlog.jsonl") if ln.get("model")]
    cause_set = verdict.get("cause_set") or []
    return {
        "parts": parts(cfg, result.modes),
        "cause": cause_set[0]["cause_label"] if cause_set else None,
        "decision": verdict.get("decision"),
        "tier": verdict.get("tier"),
        "fixed": apply.get("outcome") == "verified",
        "commit": apply.get("commit"),
        "verified": verify.get("pass") is True,
        "verify_contract": verify.get("contract"),
        "frontier_tokens": sum(ln["tokens_in"] + ln["tokens_out"] for ln in frontier),
        "cost_usd": round(sum(ln["cost_usd"] for ln in frontier), 4),
        "score": _scalar_items(score) if score else None,
    }
