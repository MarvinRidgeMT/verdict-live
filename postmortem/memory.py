"""Hand report.json to incident memory so future incidents can find it.

The memory API is Abhinav's (`sie.memory:add_incident`) and isn't on any branch yet, so this
is a labelled stub: only that one allowlisted function is ever imported (no module named by an
environment variable), and until it exists the document waits in
`<runs root>/memory_pending.jsonl`, one entry per incident, to be loaded once it does.
Either way one run-log line (component report.memory) in the run's own run log records it.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from postmortem.load import RunBundle
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

API = "sie.memory:add_incident"  # the only memory function this package will import
QUEUE_FILE = "memory_pending.jsonl"

MemoryApi = Callable[[dict[str, Any]], Any]


class MemoryApiBroken(RuntimeError):
    """The memory module exists but can't be imported or lacks the function."""


def _resolve() -> MemoryApi | None:
    """The allowlisted API function; None if its module isn't installed."""
    module_name, _, func_name = API.partition(":")
    try:
        found = importlib.util.find_spec(module_name)
    except (ImportError, ValueError):
        found = None
    if found is None:
        return None
    try:
        return getattr(importlib.import_module(module_name), func_name)
    except (ImportError, AttributeError) as exc:
        raise MemoryApiBroken(f"{type(exc).__name__}: {exc}") from exc


def _log(
    bundle: RunBundle, doc: dict[str, Any], tool: str, ok: bool, summary: str, t0: float
) -> None:
    append_runlog(
        bundle.runlog_path,
        run_id=bundle.run_id,
        incident_id=bundle.incident_id,
        component="report.memory",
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
    write_atomic(queue, "\n".join(kept) + "\n")


def write_atomic(path: Path, text: str) -> None:
    """Write via a fresh temp file in the same folder (O_EXCL, never a planted symlink)."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_memory(doc: dict[str, Any], bundle: RunBundle, *, api: MemoryApi | None = None) -> str:
    """Store `doc` (report.json) in incident memory. Returns "api" or "queued"."""
    t0 = time.perf_counter()
    installed = api is not None
    try:
        fn = api or _resolve()
        installed = fn is not None
        if fn is not None:
            ref = fn(doc)  # the API should upsert by incident_id (reruns resend the doc)
            _log(bundle, doc, "memory.api", True, f"stored via {API}: {ref}", t0)
            return "api"
    except Exception as exc:  # the report is still valid; queue it instead
        installed = True
        _log(bundle, doc, "memory.api", False, f"{API} failed: {exc}", t0)
    queue = (bundle.runs_root or bundle.run_dir.parent) / QUEUE_FILE
    _queue(queue, doc)
    why = "API failed" if installed else f"{API} not installed (stub until it exists)"
    _log(bundle, doc, "memory.queued", True, f"queued in {queue.name} ({why})", t0)
    return "queued"
