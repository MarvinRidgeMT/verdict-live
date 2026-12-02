"""Append validated run-log lines (contracts/runlog.schema.json), one JSON object per line.

    from verdict_common.runlog import append_runlog, args_digest

    append_runlog(
        "runs/run-1a2b3c4d5e6f.jsonl",
        run_id="run-1a2b3c4d5e6f", incident_id="inc-3f9a1c0b7e2d",
        component="mcp_read", tier="platform", model=None,
        tokens_in=0, tokens_out=0, cost_usd=0.0, latency_ms=41.7,
        tool="get_pods", args_digest=args_digest({"namespace": "boutique"}),
        ok=True, result_summary="12 pods, 1 not ready", evidence_id=new_id("ev"),
    )

`ts` and `schema_version` are filled in when omitted. Invalid lines raise
RunlogValidationError and nothing is written.

Every line is hash-chained (ADD-06, docs/platform/audit-chain.md): `prev_hash` is the
previous line's `hash` (or "GENESIS" on a file's first line) and
`hash = sha256(prev_hash + canonical_json(line without hash))`. Each file is its own
chain. An exclusive flock around read-last-hash + append keeps concurrent writers (in
any process) on one valid chain, so **always write run-log lines with append_runlog**.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from verdict_common.signing import canonical_json

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "runlog.schema.json"
SCHEMA_VERSION = "1.0"
DIGEST_HEX_CHARS = 16
GENESIS = "GENESIS"
CHAIN_FIELDS = ("prev_hash", "hash")
_TAIL_CHUNK = 8192
_HEX = frozenset("0123456789abcdef")
log = logging.getLogger(__name__)


class RunlogValidationError(ValueError):
    """A run-log line does not match contracts/runlog.schema.json."""


def utc_now_iso() -> str:
    """UTC ISO-8601 with milliseconds, e.g. 2026-11-30T22:41:07.123Z."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def args_digest(args: Any) -> str:
    """sha256 of the canonical JSON of `args`, first 16 hex characters."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:DIGEST_HEX_CHARS]


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _encode(line: dict[str, Any]) -> str:
    """Strict JSON: NaN and Infinity pass `minimum: 0` but aren't valid JSON."""
    try:
        return json.dumps(line, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError as exc:
        raise RunlogValidationError(f"invalid run-log line: {exc}") from exc


def validate_runlog_line(line: dict[str, Any]) -> None:
    errors = sorted(_validator().iter_errors(line), key=lambda e: list(e.absolute_path))
    if errors:
        details = "; ".join(
            f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors
        )
        raise RunlogValidationError(f"invalid run-log line: {details}")
    _encode(line)


def line_hash(line: dict[str, Any]) -> str:
    """sha256(prev_hash + canonical_json(line without `hash`)), hex."""
    body = {k: v for k, v in line.items() if k != "hash"}
    prev = str(line.get("prev_hash", ""))
    return hashlib.sha256(prev.encode("utf-8") + canonical_json(body)).hexdigest()


def is_hex_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _tail(fh: Any) -> tuple[bytes | None, bool]:
    """(last line without its newline, whether the file ends with a newline); (None, True)
    for an empty file."""
    end = fh.seek(0, 2)
    if end == 0:
        return None, True
    buf = b""
    pos = end
    while pos > 0:
        step = min(_TAIL_CHUNK, pos)
        pos -= step
        fh.seek(pos)
        buf = fh.read(step) + buf
        if buf.rstrip(b"\n").count(b"\n") >= 1:
            break
    complete = buf.endswith(b"\n")
    body = buf[:-1] if complete else buf
    return body.rsplit(b"\n", 1)[-1], complete


def _prev_hash(fh: Any, path: Path) -> str:
    """The last line's `hash`. A damaged last line (hand-written, legacy or torn) never
    blocks a writer: the new line chains onto sha256 of its raw bytes, and the damaged
    line stays in the file for `make audit-verify` to report."""
    last, complete = _tail(fh)
    if last is None:
        return GENESIS
    if not complete:
        fh.write(b"\n")  # terminate the torn line so ours starts on its own line
    try:
        prev = json.loads(last).get("hash")
    except (ValueError, AttributeError):
        prev = None
    if is_hex_hash(prev) and complete:
        return prev
    log.warning("%s: last line is damaged; chaining past it (make audit-verify reports it)", path)
    return hashlib.sha256(last).hexdigest()


def append_runlog(path: str | Path, **fields: Any) -> dict[str, Any]:
    """Validate `fields` as one run-log line, chain it and append it to `path`.

    Returns the line written, including `prev_hash` and `hash`.
    """
    supplied = [f for f in CHAIN_FIELDS if f in fields]
    if supplied:
        raise RunlogValidationError(
            f"invalid run-log line: {', '.join(supplied)} is set by append_runlog, not the caller"
        )
    line = {"schema_version": SCHEMA_VERSION, "ts": utc_now_iso(), **fields}
    validate_runlog_line(line)

    def build(prev: str) -> dict[str, Any]:
        chained = {**line, "prev_hash": prev}
        return {**chained, "hash": line_hash(chained)}

    return chained_append(path, build)


def chained_append(path: str | Path, build: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    """Append `build(prev_hash)` as one line, holding an exclusive flock on the file while
    reading the last line's hash and writing. `build` must return the complete line."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)  # released when the file is closed
        line = build(_prev_hash(fh, target))
        # One write() in append mode, under the lock: no interleaving, no lost link.
        fh.write((_encode(line) + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    return line
