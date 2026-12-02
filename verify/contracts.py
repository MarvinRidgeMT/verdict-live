"""Load verify/contracts.yaml into immutable Contract objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from verify.checks import REGISTRY

CONTRACTS_PATH = Path(__file__).with_name("contracts.yaml")
MODES = ("continuous", "end")


@dataclass(frozen=True)
class CheckSpec:
    check: str
    params: dict[str, Any] = field(default_factory=dict)
    mode: str = "continuous"

    @property
    def label(self) -> str:
        """Unique within a contract: the same check can appear with two scopes."""
        scope = self.params.get("scope")
        return f"{self.check}[{scope}]" if scope else self.check


@dataclass(frozen=True)
class Contract:
    id: str
    description: str
    checks: tuple[CheckSpec, ...]


class ContractError(ValueError):
    pass


def _spec(raw: dict[str, Any], where: str) -> CheckSpec:
    check = raw.get("check")
    if check not in REGISTRY:
        raise ContractError(f"{where}: unknown check {check!r}")
    mode = raw.get("mode", "continuous")
    if mode not in MODES:
        raise ContractError(f"{where}: mode must be one of {MODES}")
    return CheckSpec(check, dict(raw.get("params") or {}), mode)


@cache
def load_contracts(path: Path = CONTRACTS_PATH) -> dict[str, Contract]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    system = [_spec(raw, "system_checks") for raw in doc.get("system_checks", [])]
    contracts: dict[str, Contract] = {}
    for cid, body in doc["contracts"].items():
        specs = [_spec(raw, cid) for raw in body["checks"]]
        specs += [s for s in system if s.label not in {x.label for x in specs}]
        labels = [s.label for s in specs]
        if len(labels) != len(set(labels)):
            raise ContractError(f"{cid}: duplicate check labels {labels}")
        contracts[cid] = Contract(cid, " ".join(body["description"].split()), tuple(specs))
    return contracts


def get_contract(contract_id: str) -> Contract:
    contracts = load_contracts()
    if contract_id not in contracts:
        raise ContractError(f"unknown contract {contract_id!r}; known: {sorted(contracts)}")
    return contracts[contract_id]
