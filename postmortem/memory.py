"""Hand the postmortem to incident memory so future incidents can find it.

The memory API is Abhinav's and isn't on any branch yet. We call the function named by
$VERDICT_MEMORY_API (`module:function`, default `sie.memory:add_incident`) with the
postmortem.json dict. If it isn't installed or fails, the document is queued in
`runs/memory_pending.jsonl` so it can be loaded once the API exists. Either way one run-log
line (component postmortem.memory) records what happened.
"""

from __future__ import annotations

import importlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

DEFAULT_API = "sie.memory:add_incident"
QUEUE_FILE = "memory_pending.jsonl"


def _resolve(spec: str) -> Callable[[dict[str, Any]], Any] | None:
    module_name, _, func_name = spec.partition(":")
    try:
        return getattr(importlib.import_module(module_name), func_name or "add_incident")
    except (ImportError, AttributeError):
        return None


def _log(run_dir: Path, doc: dict[str, Any], tool: str, ok: bool, summary: str, t0: float) -> None:
    runlog = run_dir / "runlog.jsonl"
    run_ids = [json.loads(x)["run_id"] for x in runlog.read_text().splitlines() if x.strip()]
    append_runlog(
        runlog,
        run_id=os.environ.get("VERDICT_RUN_ID") or (run_ids[-1] if run_ids else new_id("run")),
        incident_id=doc["incident_id"],
        component="postmortem.memory",
        tier="platform",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool=tool,
        args_digest=args_digest(doc),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=new_id("ev"),
    )


def write_memory(doc: dict[str, Any], run_dir: Path, *, api: str | None = None) -> str:
    """Store `doc` (postmortem.json) in incident memory. Returns "api" or "queued"."""
    spec = api or os.environ.get("VERDICT_MEMORY_API") or DEFAULT_API
    t0 = time.perf_counter()
    fn = _resolve(spec)
    if fn is not None:
        try:
            ref = fn(doc)
        except Exception as exc:  # the postmortem is still valid; queue it instead
            _log(run_dir, doc, "memory.api", False, f"{spec} failed: {exc}", t0)
        else:
            _log(run_dir, doc, "memory.api", True, f"stored via {spec}: {ref}", t0)
            return "api"
    queue = run_dir.parent / QUEUE_FILE
    with queue.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
    why = "API failed" if fn is not None else f"{spec} not installed"
    _log(run_dir, doc, "memory.queued", True, f"queued in {queue.name} ({why})", t0)
    return "queued"
