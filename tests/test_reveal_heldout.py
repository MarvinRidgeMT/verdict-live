"""scripts/guards/reveal_heldout.py (`make reveal-heldout`) against a throwaway git repo."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARDS = Path(__file__).resolve().parents[1] / "scripts" / "guards"
BODY = b"kind: ConfigMap\nmetadata: {name: variant-c}\n"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    ).stdout


def _reveal(repo: Path, today: str):
    env = {**os.environ, **GIT_ENV, "VERDICT_GUARD_TODAY": today}
    env.pop("VERDICT_REVEAL_HELDOUT", None)
    return subprocess.run(
        [sys.executable, str(GUARDS / "reveal_heldout.py")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".gitignore").write_text("faults/heldout/\n")
    sha = hashlib.sha256(BODY).hexdigest()
    (tmp_path / "faults").mkdir()
    (tmp_path / "faults" / "heldout.sha256").write_text(f"{sha}  faults/heldout/oom/c.yaml\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "pre-register hashes")
    (tmp_path / "faults" / "heldout" / "oom").mkdir(parents=True)
    (tmp_path / "faults" / "heldout" / "oom" / "c.yaml").write_bytes(BODY)
    return tmp_path


def test_reveal_commits_heldout_with_marker_and_passes_history_guard(repo: Path) -> None:
    result = _reveal(repo, "2026-12-06")
    assert result.returncode == 0, result.stdout + result.stderr
    files = _git(repo, "show", "--name-only", "--format=%B", "HEAD")
    assert "Verdict-Reveal: heldout" in files
    assert "faults/heldout/oom/c.yaml" in files
    assert "faults/heldout/REVEALED" in files
    check = subprocess.run(
        [sys.executable, str(GUARDS / "check.py"), "history"],
        cwd=repo,
        env={**os.environ, "VERDICT_GUARD_TODAY": "2026-12-06"},
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout


def test_reveal_refuses_before_date(repo: Path) -> None:
    result = _reveal(repo, "2026-12-05")
    assert result.returncode == 1
    assert "2026-12-06" in result.stderr
    assert _git(repo, "rev-list", "--count", "HEAD").strip() == "1"


def test_reveal_refuses_hash_mismatch(repo: Path) -> None:
    (repo / "faults" / "heldout" / "oom" / "c.yaml").write_bytes(b"edited after registration")
    result = _reveal(repo, "2026-12-06")
    assert result.returncode == 1
    assert "hash mismatch" in result.stderr


def test_reveal_refuses_unregistered_file(repo: Path) -> None:
    (repo / "faults" / "heldout" / "oom" / "extra.yaml").write_bytes(b"not pre-registered")
    result = _reveal(repo, "2026-12-06")
    assert result.returncode == 1
    assert "not in faults/heldout.sha256" in result.stderr


def test_reveal_refuses_missing_file(repo: Path) -> None:
    (repo / "faults" / "heldout" / "oom" / "c.yaml").unlink()
    result = _reveal(repo, "2026-12-06")
    assert result.returncode == 1
    assert "missing" in result.stderr


def test_reveal_refuses_other_staged_changes(repo: Path) -> None:
    (repo / "README.md").write_text("unrelated\n")
    _git(repo, "add", "README.md")
    result = _reveal(repo, "2026-12-06")
    assert result.returncode == 1
    assert "staged" in result.stderr
