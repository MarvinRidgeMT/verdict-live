"""Learn from approval must be off in every eval (docs/demo/learn-from-approval.md).

Fails if the eval config, the agent config the eval runs with, or any command or env the eval
hands the agent turns it on, and checks that each harness forces it off explicitly.
"""

from pathlib import Path
from typing import Any

import yaml
from verdict_eval import tier1_gate
from verdict_eval.config import REPO_ROOT, load_config
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.sut import LEARN_ENV, LEARN_OFF, SutContext, VerdictSut, sut_env

from agent.config import load_config as load_agent_config
from agent.tier0.memory import learn_enabled

FLAG = "learn_from_approvals"
EVAL_CONFIG = REPO_ROOT / "eval" / "verdict_eval" / "config.yaml"


def _truthy_flags(node: Any, path: str = "") -> list[str]:
    """Every key named like the flag (or the env var) whose value isn't plainly off."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key) in (FLAG, LEARN_ENV) and str(value).strip().lower() not in (
                "false",
                "0",
                "off",
                "no",
                "none",
            ):
                found.append(here)
            found += _truthy_flags(value, here)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found += _truthy_flags(value, f"{path}[{i}]")
    return found


def test_eval_config_never_turns_learning_on():
    raw = yaml.safe_load(EVAL_CONFIG.read_text(encoding="utf-8"))
    assert _truthy_flags(raw) == []
    assert LEARN_ENV not in EVAL_CONFIG.read_text(encoding="utf-8").replace(
        f"{LEARN_ENV}: {LEARN_OFF}", ""
    )


def test_agent_config_the_eval_runs_with_has_learning_off():
    """The eval's verdict command passes no --config, so the agent loads agent/config.yaml."""
    command = load_config()["systems"]["verdict"]["command"]
    configs = [Path(command[i + 1]) for i, part in enumerate(command) if part == "--config"]
    for path in configs or [REPO_ROOT / "agent" / "config.yaml"]:
        cfg = load_agent_config(path if path.is_absolute() else REPO_ROOT / path)
        assert _truthy_flags(cfg) == [], path
        assert learn_enabled(cfg, {}) is False, path


def test_sut_env_forces_learning_off_even_if_the_shell_turns_it_on(tmp_path, monkeypatch):
    monkeypatch.setenv(LEARN_ENV, "1")
    cfg = load_config()
    ctx = SutContext(
        system="verdict",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=FixturePlatform(tmp_path),
        cfg=cfg,
    )
    env = sut_env(ctx, cfg["systems"]["verdict"]["kubeconfig_key"])
    assert env[LEARN_ENV] == LEARN_OFF
    # ...and the env wins over the config, so even a config that says true stays off.
    assert learn_enabled({"tier0": {FLAG: True}}, env) is False
    assert "--config" not in VerdictSut().command(ctx)


def test_tier1_gate_agent_run_forces_learning_off(tmp_path, monkeypatch):
    monkeypatch.setenv(LEARN_ENV, "1")
    seen = {}

    class Done:
        returncode = 0

    def fake_run(cmd, **kwargs):
        seen.update(kwargs["env"])
        return Done()

    monkeypatch.setattr(tier1_gate.subprocess, "run", fake_run)
    tier1_gate.agent_subprocess(tmp_path / "i.json", tmp_path / "run", "run-0123456789ab")
    assert seen[LEARN_ENV] == LEARN_OFF
