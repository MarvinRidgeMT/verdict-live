"""Load and validate Tier 0 playbooks (`playbooks/*.yaml`).

A playbook is data: the rule that selects it (`match`), the facts to confirm before acting
(`diagnose`), the kind of fix and its bounds (`fix_template`, `limits`), the fields whose
drift it re-syncs (`watch`), the verify contract and a runbook. Everything is validated at
load time so a typo fails loudly instead of silently disabling a check.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent.tier0.conditions import ConditionError, parse
from agent.tier0.facts import FACT_NAMES

PLAYBOOK_DIR = Path(__file__).parent / "playbooks"
DRIFT_PLAYBOOK = "drift_resync.yaml"

FIX_KINDS = frozenset({"set_memory_limit", "restore_field_from_commit", "revert_commit", "resync"})
# Named live checks implemented in agent/tier0/diagnose.py (read-only).
CHECKS = frozenset({"selector_mismatch_live", "env_var_absent_live"})
WATCH_FIELDS = {
    "Deployment": frozenset({"resources", "env", "image", "probes"}),
    "Service": frozenset({"selector"}),
}
# verify/contracts on anish/verify (P3); Tier 0 only names them.
VERIFY_CONTRACTS = frozenset(
    {"oom", "crashloop_env", "stuck_rollout", "bad_probe", "wrong_selector"}
)
REQUIRED = (
    "id",
    "cause",
    "target_kind",
    "match",
    "watch",
    "diagnose",
    "fix_template",
    "limits",
    "verify_contract",
    "runbook_ref",
)


class PlaybookError(ValueError):
    """A playbook file is malformed."""


@dataclass(frozen=True)
class Playbook:
    id: str
    cause: str
    target_kind: str
    match: tuple[str, ...]
    watch: tuple[str, ...]
    diagnose: tuple[dict[str, Any], ...]
    fix_template: dict[str, Any]
    limits: dict[str, Any]
    verify_contract: dict[str, Any]
    runbook_ref: str
    path: Path


def _check_condition(expr: str, known: set[str] | frozenset[str], where: str) -> None:
    try:
        fact, _, _ = parse(expr)
    except ConditionError as exc:
        raise PlaybookError(f"{where}: bad condition: {exc}") from exc
    if fact not in known:
        raise PlaybookError(f"{where}: unknown fact {fact!r}")


def _validate_diagnose(steps: Any, facts: frozenset[str], where: str) -> tuple[dict, ...]:
    if not isinstance(steps, list):
        raise PlaybookError(f"{where}: diagnose must be a list")
    known = set(facts)
    for i, step in enumerate(steps):
        kinds = [k for k in ("promql", "require", "check") if k in step]
        if len(kinds) != 1:
            raise PlaybookError(f"{where}: diagnose[{i}] needs exactly one of promql/require/check")
        if "promql" in step:
            if not step.get("save_as"):
                raise PlaybookError(f"{where}: diagnose[{i}] promql needs save_as")
            known.add(step["save_as"])
        elif "require" in step:
            fact, _, _ = parse(step["require"]) if _parses(step["require"]) else ("", "", "")
            if fact not in known:
                raise PlaybookError(f"{where}: diagnose[{i}] require uses unknown fact {fact!r}")
        elif step["check"] not in CHECKS:
            raise PlaybookError(f"{where}: diagnose[{i}] unknown check {step['check']!r}")
    return tuple(steps)


def _parses(expr: str) -> bool:
    try:
        parse(expr)
    except ConditionError:
        return False
    return True


def load_playbook(path: Path) -> Playbook:
    where = path.name
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    missing = [k for k in REQUIRED if k not in data]
    if missing:
        raise PlaybookError(f"{where}: missing keys {missing} (limits etc. are required)")
    kind = data["target_kind"]
    if kind not in FACT_NAMES:
        raise PlaybookError(f"{where}: target_kind must be one of {sorted(FACT_NAMES)}")
    facts = FACT_NAMES[kind]
    match = tuple((data["match"] or {}).get("all", []))
    for expr in match:
        _check_condition(expr, facts, where)
    watch = tuple(data["watch"])
    if not watch or set(watch) - WATCH_FIELDS[kind]:
        raise PlaybookError(
            f"{where}: watch must be a non-empty subset of {sorted(WATCH_FIELDS[kind])}"
        )
    fix = data["fix_template"]
    if fix.get("kind") not in FIX_KINDS:
        raise PlaybookError(f"{where}: unknown fix kind {fix.get('kind')!r}")
    limits = data["limits"]
    if limits.get("max_patches") != 1:
        raise PlaybookError(f"{where}: limits.max_patches must be 1")
    contract = data["verify_contract"]
    if contract.get("name") not in VERIFY_CONTRACTS:
        raise PlaybookError(f"{where}: unknown verify contract {contract.get('name')!r}")
    if not (PLAYBOOK_DIR.parent / data["runbook_ref"]).is_file():
        raise PlaybookError(f"{where}: runbook {data['runbook_ref']!r} not found")
    return Playbook(
        id=data["id"],
        cause=data["cause"],
        target_kind=kind,
        match=match,
        watch=watch,
        diagnose=_validate_diagnose(data["diagnose"], facts, where),
        fix_template=fix,
        limits=limits,
        verify_contract=contract,
        runbook_ref=data["runbook_ref"],
        path=path,
    )


def load_playbooks(directory: Path = PLAYBOOK_DIR) -> dict[str, Playbook]:
    """Cause playbooks keyed by cause label (the drift overlay is loaded separately)."""
    books: dict[str, Playbook] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name == DRIFT_PLAYBOOK:
            continue
        book = load_playbook(path)
        if book.cause in books:
            raise PlaybookError(f"two playbooks for cause {book.cause!r}")
        books[book.cause] = book
    return books


def load_drift_playbook(directory: Path = PLAYBOOK_DIR) -> Playbook:
    return load_playbook(directory / DRIFT_PLAYBOOK)
