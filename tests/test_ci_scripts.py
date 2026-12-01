"""scripts/ci/run.sh and scripts/guards/secrets.sh behaviour that CI depends on."""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def test_make_ci_reports_a_failure_hidden_behind_a_passing_command(tmp_path: Path) -> None:
    # A fake uv that fails only `ruff check`; `ruff format --check` after it passes.
    fake = tmp_path / "uv"
    fake.write_text('#!/bin/bash\n[[ "$*" == *"ruff check"* ]] && exit 1\nexit 0\n')
    fake.chmod(0o755)
    env = {**os.environ, "UV": str(fake)}
    result = subprocess.run(
        [str(REPO / "scripts/ci/run.sh"), "all"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 1, result.stdout
    assert "FAILED: lint" in result.stdout


@pytest.fixture
def leaky_repo(tmp_path: Path) -> Path:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
    env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "color.ui", "always"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "color.diff", "always"], cwd=tmp_path, check=True)
    key = "sk-ant-" + "api03-" + "k9" * 24
    (tmp_path / "settings.py").write_text(f'KEY = "{key}"\n')
    subprocess.run(["git", "add", "."], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "commit", "-qm", "leak"], cwd=tmp_path, env=env, check=True)
    return tmp_path


def test_secrets_history_catches_key_even_with_forced_git_colors(leaky_repo: Path) -> None:
    result = subprocess.run(
        [str(REPO / "scripts/guards/secrets.sh"), "history"],
        cwd=leaky_repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "verdict-anthropic-key" in result.stdout + result.stderr
