"""Agent configuration: `agent/config.yaml`, shared with the P5 baseline.

    from agent.config import load_config, cost_usd, TokenUsage
    cfg = load_config()                      # or load_config("path/to/test.yaml")
    cost_usd(cfg, "claude-opus-5-5", TokenUsage(input=1000, output=200))
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = Path(__file__).resolve().with_name("config.yaml")
PRICE_KEYS = ("input", "output", "cache_write", "cache_read")
POLICIES = ("interactive", "auto-approve-if-gate-passes", "deny-all")
_REQUIRED = (
    "model",
    "max_turns",
    "budget",
    "routing",
    "retry",
    "model_route",
    "prices",
    "coverage_level",
)


class ConfigError(RuntimeError):
    """agent/config.yaml is missing something the agent needs."""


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
        """Input (incl. cache) + output: what `frontier_tokens` and the eval's token_cap count."""
        return self.input + self.output + self.cache_read + self.cache_write


def _on_off(value: Any) -> str:
    """YAML reads a bare `on` as True; keep the agent's own spelling."""
    if isinstance(value, bool):
        return "on" if value else "off"
    text = str(value).strip().lower()
    if text not in ("on", "off"):
        raise ConfigError(f"sie must be on or off, not {value!r}")
    return text


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load and check the agent config (default: agent/config.yaml)."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    try:
        cfg = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read agent config {target}: {exc}") from exc
    missing = [k for k in _REQUIRED if k not in cfg]
    if missing:
        raise ConfigError(f"{target} is missing {missing}")
    cfg["sie"] = _on_off(cfg.get("sie", "on"))
    if cfg.get("approval_policy_default", "interactive") not in POLICIES:
        raise ConfigError(f"approval_policy_default must be one of {POLICIES}")
    model_price(cfg, cfg["model"])  # fail at start-up, not after the first model call
    return cfg


def model_price(cfg: Mapping[str, Any], model: str) -> dict[str, float]:
    """USD per million tokens for `model`. Fails loudly when a price is missing."""
    entry = (cfg.get("prices") or {}).get(model)
    if entry is None:
        raise ConfigError(f"no price for model {model!r} in agent/config.yaml `prices`")
    missing = [k for k in PRICE_KEYS if entry.get(k) is None]
    if missing:
        raise ConfigError(f"price for {model!r} has no {missing}")
    return {k: float(entry[k]) for k in PRICE_KEYS}


def cost_usd(cfg: Mapping[str, Any], model: str, usage: TokenUsage) -> float:
    """API list-price equivalent of `usage` on `model`."""
    p = model_price(cfg, model)
    return (
        usage.input * p["input"]
        + usage.output * p["output"]
        + usage.cache_write * p["cache_write"]
        + usage.cache_read * p["cache_read"]
    ) / 1_000_000


def repo_path(value: str | Path, root: Path = REPO_ROOT) -> Path:
    """A config path relative to the repo root (absolute paths pass through)."""
    path = Path(value)
    return path if path.is_absolute() else root / path
