"""Hand the postmortem to incident memory so future incidents can find it.

The memory API is Abhinav's and isn't on any branch yet. We call the function named by
$VERDICT_MEMORY_API (`module:function`, default `sie.memory:add_incident`) with the
postmortem.json dict. If it isn't installed or fails, the document is queued in
`runs/memory_pending.jsonl` so it can be loaded once the API exists. Either way one run-log
line (component postmortem.memory) records what happened.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from postmortem.load import read_runlog
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

DEFAULT_API = "sie.memory:add_incident"
QUEUE_FILE = "memory_pending.jsonl"


class MemoryApiBroken(RuntimeError):
    """The memory module exists but can't be imported or lacks the function."""


def _resolve(spec: str) -> Callable[[dict[str, Any]], Any] | None:
    """The API function, None if its module isn't installed; MemoryApiBroken if it is but fails.

    The spec comes from the operator's environment (trusted, like any other VERDICT_* setting):
    it names Python code to import and call, so never set it from untrusted input.
    """
    module_name, _, func_name = spec.partition(":")
    if module_name not in sys.modules:
        try:
            found = importlib.util.find_spec(module_name)
        except (ImportError, ValueError):
            found = None
        if found is None:
            return None
    try:
        return getattr(importlib.import_module(module_name), func_name or "add_incident")
    except (ImportError, AttributeError) as exc:
        raise MemoryApiBroken(f"{type(exc).__name__}: {exc}") from exc


def _log(run_dir: Path, doc: dict[str, Any], tool: str, ok: bool, summary: str, t0: float) -> None:
    runlog = run_dir / "runlog.jsonl"
    mine = read_runlog(runlog, doc["incident_id"]) if runlog.exists() else ()
    append_runlog(
        runlog,
        run_id=os.environ.get("VERDICT_RUN_ID") or (mine[-1]["run_id"] if mine else new_id("run")),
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


def _queue(queue: Path, doc: dict[str, Any]) -> None:
    """Keep one pending entry per incident: a rerun replaces the earlier one."""
    kept = []
    if queue.exists():
        for raw in queue.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(raw).get("incident_id") != doc["incident_id"]:
                    kept.append(raw)
            except (json.JSONDecodeError, AttributeError):
                kept.append(raw)  # not ours to drop
    kept.append(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    tmp = queue.with_name(f".{queue.name}.tmp")
    tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
    os.replace(tmp, queue)


def write_memory(doc: dict[str, Any], run_dir: Path, *, api: str | None = None) -> str:
    """Store `doc` (postmortem.json) in incident memory. Returns "api" or "queued"."""
    spec = api or os.environ.get("VERDICT_MEMORY_API") or DEFAULT_API
    t0 = time.perf_counter()
    try:
        fn = _resolve(spec)
        installed = fn is not None
        if fn is not None:
            ref = fn(doc)  # the API should upsert by incident_id (reruns resend the doc)
            _log(run_dir, doc, "memory.api", True, f"stored via {spec}: {ref}", t0)
            return "api"
    except Exception as exc:  # the postmortem is still valid; queue it instead
        installed = True
        _log(run_dir, doc, "memory.api", False, f"{spec} failed: {exc}", t0)
    queue = run_dir.resolve().parent / QUEUE_FILE
    _queue(queue, doc)
    why = "API failed" if installed else f"{spec} not installed"
    _log(run_dir, doc, "memory.queued", True, f"queued in {queue.name} ({why})", t0)
    return "queued"
