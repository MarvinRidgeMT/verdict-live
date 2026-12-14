from verdict_demo import config, doctor
from verdict_demo.doctor import Check


def _ok_claude():
    return Check(config.CLAUDE, "ok", "logged in"), True


def test_token_missing_blocks_every_scenario(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .secrets/anthropic-eval.key here
    checks, available = doctor.check_requirements({config.SIE_KEY: "x"}, _ok_claude())
    assert config.CLAUDE_TOKEN not in available
    assert any(c.name == config.CLAUDE_TOKEN and c.status == "warn" for c in checks)
    # The eval runner starts every system with an explicit credential, even Tier 0 ones. The
    # red-team runner (obedient mode) starts no agent, so it needs none.
    eval_scenarios = [s for s in config.SCENARIOS if s.runner == config.RUNNER_EVAL]
    assert eval_scenarios
    assert all(config.CLAUDE_TOKEN in s.needs for s in eval_scenarios)


def test_token_or_key_file_counts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _, available = doctor.check_requirements({config.CLAUDE_TOKEN: "t"}, _ok_claude())
    assert config.CLAUDE_TOKEN in available
    (tmp_path / ".secrets").mkdir()
    (tmp_path / config.EVAL_API_KEY_FILE).write_text("k")
    _, available = doctor.check_requirements({}, _ok_claude())
    assert config.CLAUDE_TOKEN in available
