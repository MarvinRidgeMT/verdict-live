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
`hash = sha256(prev_hash + canonical_json(line without hash and mac))`. Each file is its
own chain. An exclusive flock around read-last-hash + append keeps concurrent writers (in
any process) on one valid chain, so **always write run-log lines with append_runlog**.

The chain is also keyed (red team EF-06): `mac = HMAC-SHA256(chain_key,
canonical_json(line without mac))`, where `chain_key = HMAC-SHA256(platform key,
CHAIN_KEY_LABEL)`. The line includes `prev_hash` and `hash`, so each MAC binds the line
to the link before it. A plain hash chain can be rewritten and fully recomputed by anyone
who can write the file; the MACs can only be recomputed by someone holding the platform
key, so a rewrite before `seal_runlog` runs is still detected. The label keeps run-log
MACs and document signatures (same platform key) from ever being interchangeable.

Threat model, plainly: the key protects against the *model* (Verdict's Tier 1 or the
baseline), whose tools can't reach `.secrets/` (verdict-read denies the path; the
baseline's Bash is limited to `kubectl *` as baseline-patcher). It does **not** protect
against code in the agent or baseline *processes*: they run as the same OS user, and
append_runlog loads the key in-process to write the MAC (agent/apply.py also loads it to
check verify results). A compromised harness could forge MACs.

If the key can't be loaded, append_runlog still writes the line (it must never block a
platform writer) but without `mac`, and logs a warning; `make audit-verify` then fails it
as an unkeyed line.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from verdict_common.signing import SigningKeyError, canonical_json, load_key

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "runlog.schema.json"
SCHEMA_VERSION = "1.0"
DIGEST_HEX_CHARS = 16
GENESIS = "GENESIS"
MAC_FIELD = "mac"
CHAIN_FIELDS = ("prev_hash", "hash", MAC_FIELD)
CHAIN_KEY_LABEL = b"verdict-live/runlog-chain-key/v1"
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
    """sha256(prev_hash + canonical_json(line without `hash` and `mac`)), hex."""
    body = {k: v for k, v in line.items() if k not in ("hash", MAC_FIELD)}
    prev = str(line.get("prev_hash", ""))
    return hashlib.sha256(prev.encode("utf-8") + canonical_json(body)).hexdigest()


def chain_key(key: bytes) -> bytes:
    """The run-log MAC key, derived from the platform key with a fixed label (domain
    separation: a run-log MAC can never pass as a document signature, or the reverse)."""
    return hmac.new(key, CHAIN_KEY_LABEL, hashlib.sha256).digest()


def line_mac(line: dict[str, Any], key: bytes) -> str:
    """HMAC-SHA256(chain_key(key), canonical_json(line without `mac`)), hex. `key` is the
    platform key (signing.load_key); the line must already carry `prev_hash` and `hash`."""
    body = {k: v for k, v in line.items() if k != MAC_FIELD}
    return hmac.new(chain_key(key), canonical_json(body), hashlib.sha256).hexdigest()


def mac_matches(line: dict[str, Any], key: bytes) -> bool:
    """True if the line's `mac` was made with `key` over exactly this line (constant time)."""
    mac = line.get(MAC_FIELD)
    if not isinstance(mac, str):
        return False
    return hmac.compare_digest(mac, line_mac(line, key))


_warned_no_key = False


def _writer_key() -> bytes | None:
    """The platform key, or None (warned once per process) if it can't be loaded."""
    global _warned_no_key
    try:
        return load_key()
    except SigningKeyError as exc:
        if not _warned_no_key:
            _warned_no_key = True
            log.warning("run-log lines written without a mac (audit-verify fails them): %s", exc)
        return None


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

    Returns the line written, including `prev_hash`, `hash` and (with the key) `mac`.
    """
    supplied = [f for f in CHAIN_FIELDS if f in fields]
    if supplied:
        raise RunlogValidationError(
            f"invalid run-log line: {', '.join(supplied)} is set by append_runlog, not the caller"
        )
    line = {"schema_version": SCHEMA_VERSION, "ts": utc_now_iso(), **fields}
    validate_runlog_line(line)

    key = _writer_key()

    def build(prev: str) -> dict[str, Any]:
        chained = {**line, "prev_hash": prev}
        hashed = {**chained, "hash": line_hash(chained)}
        return hashed if key is None else {**hashed, MAC_FIELD: line_mac(hashed, key)}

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
