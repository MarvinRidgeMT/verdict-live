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
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "runlog.schema.json"
SCHEMA_VERSION = "0.1"
DIGEST_HEX_CHARS = 16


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


def append_runlog(path: str | Path, **fields: Any) -> dict[str, Any]:
    """Validate `fields` as one run-log line and append it to `path`. Returns the line written."""
    line = {"schema_version": SCHEMA_VERSION, "ts": utc_now_iso(), **fields}
    validate_runlog_line(line)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = _encode(line) + "\n"
    # One write() per line in append mode keeps concurrent writers from interleaving.
    with target.open("a", encoding="utf-8") as fh:
        fh.write(encoded)
    return line
