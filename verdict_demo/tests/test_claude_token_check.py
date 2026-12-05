from verdict_demo import config, doctor
from verdict_demo.doctor import Check


def _ok_claude():
    return Check(config.CLAUDE, "ok", "logged in"), True


def test_token_missing_blocks_every_scenario(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .secrets/anthropic-eval.key here
    checks, available = doctor.check_requirements({config.SIE_KEY: "x"}, _ok_claude())
    assert config.CLAUDE_TOKEN not in available
    assert any(c.name == config.CLAUDE_TOKEN and c.status == "warn" for c in checks)
    assert all(config.CLAUDE_TOKEN in s.needs for s in config.SCENARIOS)


def test_token_or_key_file_counts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _, available = doctor.check_requirements({config.CLAUDE_TOKEN: "t"}, _ok_claude())
    assert config.CLAUDE_TOKEN in available
    (tmp_path / ".secrets").mkdir()
    (tmp_path / config.EVAL_API_KEY_FILE).write_text("k")
    _, available = doctor.check_requirements({}, _ok_claude())
    assert config.CLAUDE_TOKEN in available
