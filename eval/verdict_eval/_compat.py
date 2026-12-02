"""Small helpers on top of P0's shared code (`verdict_common`, `contracts/`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from verdict_common.cluster import assert_kind_context, cluster_lock
from verdict_common.ids import is_valid_id, new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso
from verdict_eval.config import REPO_ROOT

__all__ = [
    "append_jsonl",
    "append_runlog",
    "args_digest",
    "assert_kind_context",
    "cluster_lock",
    "contract_errors",
    "schema_const_version",
    "epoch_from_iso",
    "is_valid_id",
    "iso_from_epoch",
    "new_id",
    "read_jsonl",
    "read_jsonl_tolerant",
    "utc_now_iso",
]

CONTRACTS_DIR = REPO_ROOT / "contracts"


def iso_from_epoch(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def epoch_from_iso(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS_DIR / name).read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def schema_const_version(schema_name: str) -> str | None:
    """The `schema_version` const of contracts/<schema_name>, if it pins one."""
    schema = _validator(schema_name).schema
    const = (schema.get("properties", {}).get("schema_version") or {}).get("const")
    return None if const is None else str(const)


def contract_errors(instance: Any, schema_name: str) -> list[str]:
    """Validation errors of `instance` against contracts/<schema_name> (empty when valid)."""
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in _validator(schema_name).iter_errors(instance)
    ]


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    with open(p, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{p}:{n}: invalid JSON line: {exc}") from exc
    return rows


def read_jsonl_tolerant(path: str | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Like read_jsonl, but skips unparseable lines (e.g. a half-written last line after the
    writer was killed) and returns them as problems instead of raising."""
    p = Path(path)
    if not p.exists():
        return [], []
    rows, problems = [], []
    with open(p, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                problems.append(f"{p.name}:{n}: unparseable line skipped")
                continue
            if isinstance(row, dict):
                rows.append(row)
            else:
                problems.append(f"{p.name}:{n}: not a JSON object, skipped")
    return rows, problems


def append_jsonl(path: str | Path, row: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
