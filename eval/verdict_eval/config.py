"""Load config.yaml and look up prices. Prices are never hardcoded: a missing price is an error."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]  # eval/verdict_eval -> repo root
DEFAULT_CONFIG = PACKAGE_DIR / "config.yaml"


class ConfigError(RuntimeError):
    """Raised when config.yaml is missing something the eval needs."""


def heldout_set(name: str | None = None):  # -> faults.heldout_sets.HeldoutSet
    """The held-out set $HELDOUT_SET selects (default v1): its hash file, pre-registration,
    lock and results folder. Owned by faults/heldout_sets.py."""
    from faults import heldout_sets

    try:
        return heldout_sets.get(name)
    except heldout_sets.UnknownSetError as exc:
        raise ConfigError(str(exc)) from exc


def default_results_dir(cfg: dict[str, Any]) -> Path:
    """results/ for v1 (config paths.results_dir), the set's own folder otherwise."""
    hs = heldout_set()
    rel = cfg["paths"]["results_dir"] if hs.is_default else hs.results
    return REPO_ROOT / rel


@dataclass(frozen=True)
class TokenUsage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            self.input + other.input,
            self.output + other.output,
            self.cache_read + other.cache_read,
            self.cache_write + other.cache_write,
        )

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else DEFAULT_CONFIG
    with open(cfg_path) as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict) or "eval" not in cfg:
        raise ConfigError(f"{cfg_path} is not a verdict_eval config")
    return cfg


def with_overrides(cfg: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of cfg with dotted-key overrides applied (no mutation)."""
    out = copy.deepcopy(cfg)
    for dotted, value in overrides.items():
        node = out
        keys = dotted.split(".")
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = value
    return out


def repo_path(cfg: dict[str, Any], key: str, root: Path | None = None) -> Path:
    base = root or REPO_ROOT
    return base / cfg["paths"][key]


def tier1_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """Model settings shared by Verdict's Tier 1 and the baseline (one source of truth)."""
    t1 = cfg["models"]["tier1"]
    required = ["model", "max_tokens", "max_turns", "wall_s", "token_cap"]
    missing = [k for k in required if t1.get(k) in (None, "")]
    if missing:
        raise ConfigError(f"models.tier1 is missing {missing}")
    return dict(t1)


def model_price(cfg: dict[str, Any], model: str) -> dict[str, float]:
    """USD per million tokens for a model. Fails loudly when the price is absent."""
    prices = cfg.get("prices") or {}
    entry = prices.get(model)
    if entry is None:
        raise ConfigError(
            f"No price for model {model!r} in config.yaml `prices`. "
            "Add it from Anthropic's pricing page before scoring or budgeting."
        )
    missing = [k for k in ("input", "output", "cache_write", "cache_read") if entry.get(k) is None]
    if missing:
        raise ConfigError(
            f"Price for {model!r} has null fields {missing}. "
            "Fill them from Anthropic's pricing page."
        )
    return {k: float(entry[k]) for k in ("input", "output", "cache_write", "cache_read")}


def cost_usd(cfg: dict[str, Any], model: str, usage: TokenUsage) -> float:
    p = model_price(cfg, model)
    return (
        usage.input * p["input"]
        + usage.output * p["output"]
        + usage.cache_write * p["cache_write"]
        + usage.cache_read * p["cache_read"]
    ) / 1_000_000


def prices_ready(cfg: dict[str, Any], models: list[str]) -> list[str]:
    """Return the list of problems with prices for `models` (empty when all are set)."""
    problems = []
    for m in models:
        try:
            model_price(cfg, m)
        except ConfigError as exc:
            problems.append(str(exc))
    return problems
