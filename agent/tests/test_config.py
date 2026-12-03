from pathlib import Path

import pytest
import yaml

from agent.config import DEFAULT_CONFIG_PATH, ConfigError, TokenUsage, cost_usd, load_config


def test_default_config_has_the_s0_defaults(cfg: dict) -> None:
    assert cfg["model"] == "claude-sonnet-5-5"
    assert cfg["model_route"]["route"] == "api"
    assert cfg["max_turns"] == {"tier1_investigate": 12, "skeptic": 4, "fix": 6}
    assert cfg["budget"] == {"tier1_seconds": 240, "tier1_list_usd": 1.5}  # PREREG Dec 3
    assert cfg["routing"]["tier0_min_class_score"] == 0.5  # PREREG Dec 3, fit on train
    assert cfg["routing"]["tier0_threshold_calibrated"] is True
    assert cfg["retry"] == {"max_attempts": 4, "backoff_s": [5, 20, 60]}
    assert cfg["sie"] == "on"  # YAML's bare `on` is normalized, not True


def test_cost_is_list_price_equivalent(cfg: dict) -> None:
    usage = TokenUsage(
        input=1_000_000, output=1_000_000, cache_read=1_000_000, cache_write=1_000_000
    )
    assert cost_usd(cfg, "claude-sonnet-5-5", usage) == pytest.approx(2 + 10 + 0.1 + 2.5)
    assert cost_usd(cfg, "claude-opus-5-5", usage) == pytest.approx(4 + 20 + 0.2 + 5)


def test_unknown_model_price_fails_loudly(cfg: dict) -> None:
    with pytest.raises(ConfigError, match="no price"):
        cost_usd(cfg, "claude-unknown", TokenUsage(input=1))


def test_config_without_price_for_its_model_is_refused(tmp_path: Path) -> None:
    data = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text())
    data["prices"] = {}
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError):
        load_config(path)


def test_frontier_tokens_count_cache_too() -> None:
    assert TokenUsage(1, 2, 3, 4).total == 10
