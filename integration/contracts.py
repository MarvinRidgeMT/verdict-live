"""Validate every hand-off artifact against its contract, naming who broke it.

    violations("verdict", doc, "runs/run-x/verdict.json")
    -> ["agent (Sid) -> verify/eval (Anish): runs/run-x/verdict.json field 'tier': ..."]

Schemas come from contracts/ (P0) and, for the two contracts not drafted there yet
(evidence, apply), from integration/schemas/.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from integration.config import REPO_ROOT

P0_CONTRACTS = REPO_ROOT / "contracts"
DRAFTS = REPO_ROOT / "integration" / "schemas"


@dataclass(frozen=True)
class ContractInfo:
    schema_path: Path
    producer: str
    consumer: str


CONTRACTS: dict[str, ContractInfo] = {
    "incident": ContractInfo(
        P0_CONTRACTS / "incident.schema.json",
        "incident builder (Anish, P4)",
        "evidence (Abhinav), agent (Sid)",
    ),
    "evidence": ContractInfo(DRAFTS / "evidence.schema.json", "evidence (Abhinav)", "agent (Sid)"),
    "verdict": ContractInfo(
        P0_CONTRACTS / "verdict.schema.json", "agent (Sid)", "verify/eval (Anish)"
    ),
    "apply": ContractInfo(
        DRAFTS / "apply.schema.json", "verify apply-and-check (Anish, P3)", "eval (Anish, P5)"
    ),
    "verify": ContractInfo(
        P0_CONTRACTS / "verify.schema.json", "verify (Anish, P3)", "gate/undo/eval (Anish)"
    ),
    "runlog": ContractInfo(
        P0_CONTRACTS / "runlog.schema.json", "run-log writer", "eval (Anish, P5)"
    ),
}


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads(CONTRACTS[name].schema_path.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def field_path(parts: Any) -> str:
    """('cause_set', 1, 'cause') -> 'cause_set[1].cause'; () -> '<root>'."""
    out = ""
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "<root>"


def violations(name: str, doc: Any, artifact: str, producer: str | None = None) -> list[str]:
    """Schema errors for `doc` as contract `name`, one message per error."""
    info = CONTRACTS[name]
    who = producer or info.producer
    errors = sorted(_validator(name).iter_errors(doc), key=lambda e: list(e.absolute_path))
    return [
        f"{who} -> {info.consumer}: {artifact} field '{field_path(e.absolute_path)}': {e.message}"
        for e in errors
    ]


def runlog_violations(path: Path) -> list[str]:
    """Validate every line of a run-log file; messages carry the line number."""
    consumer = CONTRACTS["runlog"].consumer
    out: list[str] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        artifact = f"{path} line {number}"
        try:
            line = json.loads(raw)
        except json.JSONDecodeError as exc:
            out.append(f"run-log writer -> {consumer}: {artifact} is not valid JSON: {exc}")
            continue
        component = line.get("component") if isinstance(line, dict) else None
        out.extend(violations("runlog", line, artifact, producer=component or "run-log writer"))
    return out


def read_runlog(path: Path) -> list[dict[str, Any]]:
    """Parsed run-log lines (skips blanks and unparseable lines; validate separately)."""
    lines: list[dict[str, Any]] = []
    if not path.exists():
        return lines
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            lines.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return lines
