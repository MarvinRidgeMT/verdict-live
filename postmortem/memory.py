"""Hand report.json to incident memory so future incidents can find it.

The memory API is Abhinav's `evidence.memory:add_incident` (upserts by incident_id). Only
that one allowlisted function is ever imported (no module named by an environment variable).
If it isn't installed, or it fails, the document waits in `<runs root>/memory_pending.jsonl`,
one entry per incident, for `make evidence-memory-load`. `VERDICT_MEMORY=off` queues instead of
calling the API (the test session sets it), and so does a run outside the runs dir
(`VERDICT_RUNS_DIR`, default `<repo>/runs`): the store sits beside that folder, so reports of
runs in temp folders (tests, even ones that strip VERDICT_* from a subprocess) never reach it.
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

from mcp_read.paths import runs_dir
from postmortem.load import RunBundle
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

API = "evidence.memory:add_incident"  # the only memory function this package will import
QUEUE_FILE = "memory_pending.jsonl"

MemoryApi = Callable[[dict[str, Any]], Any]
OFF_ENV = "VERDICT_MEMORY"  # "off": never call the API, queue instead


def _switched_off() -> bool:
    return os.environ.get(OFF_ENV, "").strip().lower() == "off"


class MemoryApiBroken(RuntimeError):
    """The memory module exists but can't be imported or lacks the function."""


def _resolve() -> MemoryApi | None:
    """The allowlisted API function; None if its module isn't installed or memory is off."""
    if _switched_off():
        return None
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


def _in_runs_dir(root: Path) -> bool:
    return root.resolve() == runs_dir().resolve()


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
    root = bundle.runs_root or bundle.run_dir.parent
    outside = api is None and not _in_runs_dir(root)
    installed = api is not None
    try:
        fn = api or (None if outside else _resolve())
        installed = fn is not None
        if fn is not None:
            ref = fn(doc)  # the API should upsert by incident_id (reruns resend the doc)
            _log(bundle, doc, "memory.api", True, f"stored via {API}: {ref}", t0)
            return "api"
    except Exception as exc:  # the report is still valid; queue it instead
        installed = True
        _log(bundle, doc, "memory.api", False, f"{API} failed: {exc}", t0)
    queue = root / QUEUE_FILE
    _queue(queue, doc)
    if installed:
        why = "API failed"
    elif outside:
        why = "run outside the runs dir"
    elif _switched_off():
        why = f"{OFF_ENV}=off"
    else:
        why = f"{API} not installed"
    _log(bundle, doc, "memory.queued", True, f"queued in {queue.name} ({why})", t0)
    return "queued"
