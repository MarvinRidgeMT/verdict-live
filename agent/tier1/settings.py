"""Tier 1 settings. Defaults follow the S0 spec; agent/config.yaml `tier1:` overrides them.

The search weights w1-w6 are fitted on train runs only (the eval package's tier1_fit module) and
frozen in agent/config.yaml before the pre-registration commit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


@dataclass(frozen=True)
class Weights:
    w1: float = 3.0  # explained: fraction of alerting services covered
    w2: float = 1.0  # supported: relevant evidence for
    w3: float = 1.0  # contradicted: relevant evidence against
    w4: float = 1.0  # obs_true: decided predictions confirmed
    w5: float = 1.0  # obs_false: decided predictions refuted
    w6: float = 0.25  # size penalty per extra cause


@dataclass(frozen=True)
class Tier1Settings:
    weights: Weights = field(default_factory=Weights)
    decide_weight: float = 0.5
    temperature: float = 0.25
    top_k_decide: int = 3
    max_candidates: int = 15
    coverage: float = 0.90
    stub_threshold: float = 0.30
    max_turns_investigate: int = 12
    max_turns_skeptic: int = 4
    max_turns_fix: int = 6
    budget_s: float = 420.0
    budget_usd: float = 1.50
    fix_cycles: int = 1


def _coerce(base: Any, overrides: dict[str, Any]) -> Any:
    known = {f.name: f for f in fields(base)}
    unknown = set(overrides) - set(known)
    if unknown:
        raise ValueError(f"unknown tier1 settings: {sorted(unknown)}")
    values = {}
    for name, value in overrides.items():
        current = getattr(base, name)
        values[name] = (
            _coerce(current, value) if isinstance(current, Weights) else type(current)(value)
        )
    return replace(base, **values)


def load_settings(config_path: Path | None = DEFAULT_CONFIG) -> Tier1Settings:
    """Defaults, overridden by the `tier1:` section of `config_path` when it exists.

    S0's config has `max_turns: {tier1_investigate, skeptic, fix}` and
    `budget: {tier1_seconds, tier1_list_usd}` at the top level; those are read too.
    """
    if config_path is None or not config_path.exists():
        return Tier1Settings()
    return settings_from_config(yaml.safe_load(config_path.read_text(encoding="utf-8")) or {})


def settings_from_config(doc: Mapping[str, Any]) -> Tier1Settings:
    """Tier 1 settings from an already-loaded agent config (agent.config.load_config())."""
    settings = Tier1Settings()
    shared: dict[str, Any] = {}
    turns = doc.get("max_turns") or {}
    for key, name in (("tier1_investigate", "investigate"), ("skeptic", "skeptic"), ("fix", "fix")):
        if key in turns:
            shared[f"max_turns_{name}"] = turns[key]
    budget = doc.get("budget") or {}
    if "tier1_seconds" in budget:
        shared["budget_s"] = budget["tier1_seconds"]
    if "tier1_list_usd" in budget:
        shared["budget_usd"] = budget["tier1_list_usd"]
    if "coverage_level" in doc:
        shared["coverage"] = doc["coverage_level"]
    tier1 = dict(doc.get("tier1") or {})
    tier1.pop("fit", None)  # provenance of the fitted weights, not a setting
    if "weights" in tier1:
        tier1["weights"] = dict(tier1["weights"])
    return _coerce(settings, {**shared, **tier1})
