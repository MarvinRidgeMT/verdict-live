"""Output capping and per-call run-log lines with evidence ids."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp_read.paths import runs_dir
from verdict_common.ids import is_valid_id, new_id
from verdict_common.runlog import append_runlog, args_digest

log = logging.getLogger("mcp_read")

DEFAULT_MAX_CHARS = 8000
# The run-log contract requires run_id = run-<12 hex>, so "no RUN_ID" is logged under one
# per-process run id, marked with extra.adhoc = true (the spec's run_id "adhoc").
ADHOC_RUN_ID = new_id("run")
ENV_ID_PREFIX = {"RUN_ID": "run-", "INCIDENT_ID": "inc-"}


def max_chars() -> int:
    try:
        return max(500, int(os.environ.get("VERDICT_READ_MAX_CHARS", DEFAULT_MAX_CHARS)))
    except ValueError:
        return DEFAULT_MAX_CHARS


def cap(text: str, hint: str, limit: int | None = None) -> tuple[str, bool]:
    """Truncate ``text`` to ``limit`` characters with a notice saying how to narrow the query."""
    limit = limit or max_chars()
    if len(text) <= limit:
        return text, False
    notice = (
        f"\n…[truncated: showing the first {{shown}} of {len(text)} characters. "
        f"To see more, narrow the query: {hint}]"
    )
    shown = max(0, limit - len(notice) - 8)
    return text[:shown] + notice.format(shown=shown), True


def env_id(name: str) -> str | None:
    """An opaque id from the environment, or None when missing or malformed. The pattern
    (``prefix-12hex``) also guarantees it is safe as a path component."""
    value = os.environ.get(name, "")
    prefix = ENV_ID_PREFIX.get(name, "")
    return value if is_valid_id(value) and value.startswith(prefix) else None


def runlog_path() -> Path:
    explicit = os.environ.get("VERDICT_RUNLOG")
    if explicit:
        return Path(explicit)
    return runs_dir() / (env_id("INCIDENT_ID") or "adhoc") / "runlog.jsonl"


def _tier() -> str:
    tier = os.environ.get("VERDICT_TIER", "platform")
    return tier if tier in ("0", "1", "baseline", "platform") else "platform"


def logged_call(
    tool: str,
    args: dict[str, Any],
    hint: str,
    fn: Callable[[], str],
    expected: tuple[type[BaseException], ...],
) -> str:
    """Run one tool call: cap its output, write a run-log line, prefix the evidence id."""
    evidence_id = new_id("ev")
    started = time.monotonic()
    ok = True
    try:
        body = fn()
    except expected as exc:
        ok = False
        body = f"error: {exc}"
    except Exception as exc:  # noqa: BLE001 - never crash the server on one bad call
        log.exception("tool %s failed", tool)
        ok = False
        body = f"error: internal failure in {tool} ({type(exc).__name__}); try again or narrow"
    text, truncated = cap(body, hint)
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    first_line = text.splitlines()[0] if text else ""
    summary = f"{first_line[:220]} ({len(body)} chars{', truncated' if truncated else ''})"
    run_id = env_id("RUN_ID")
    try:
        append_runlog(
            runlog_path(),
            run_id=run_id or ADHOC_RUN_ID,
            incident_id=env_id("INCIDENT_ID"),
            component="mcp_read",
            tier=_tier(),
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
            tool=tool,
            args_digest=args_digest(args),
            ok=ok,
            result_summary=summary,
            evidence_id=evidence_id,
            **({} if run_id else {"extra": {"adhoc": True}}),
        )
    except Exception:  # noqa: BLE001 - fail closed: no evidence id for an unrecorded call
        log.exception("could not write run-log line for %s", tool)
        return (
            f"error: {tool} ran but could not be recorded in the run log, so its result is "
            "withheld (an evidence id would not be citable); check the server log and retry"
        )
    return f"evidence_id: {evidence_id}\n{text}"
