"""The baseline must run with Verdict's Tier 1 settings. The agent owns them in
agent/config.yaml (it never reads eval/), so eval's models.tier1 mirrors them; this test fails
when the two drift. Skipped until agent/ is on this branch."""

from pathlib import Path

import pytest
import yaml
from verdict_eval.config import REPO_ROOT, load_config

AGENT_CONFIG = REPO_ROOT / "agent" / "config.yaml"
pytestmark = pytest.mark.skipif(not AGENT_CONFIG.exists(), reason="agent/config.yaml not here yet")


def _agent() -> dict:
    return yaml.safe_load(Path(AGENT_CONFIG).read_text())


def test_baseline_model_settings_mirror_the_agent():
    agent, t1 = _agent(), load_config()["models"]["tier1"]
    assert t1["model"] == agent["model"]
    assert t1["effort"] == agent["effort"]
    assert t1["max_tokens"] == agent["max_output_tokens"]
    assert t1["max_turns"] == sum(agent["max_turns"].values())
    assert t1["list_usd_cap"] == agent["budget"]["tier1_list_usd"]


def test_prices_and_route_mirror_the_agent():
    agent, cfg = _agent(), load_config()
    assert cfg["prices"] == agent["prices"]
    assert cfg["model_route"]["route"] == agent["model_route"]["route"]
    assert cfg["model_route"]["oauth_token_env"] == agent["model_route"]["oauth_token_env"]
