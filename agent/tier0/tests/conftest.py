"""Tier 0 test fixtures. Test dirs have no __init__.py (importlib mode), so put this
directory on sys.path for the shared `tier0_builders` helper."""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

REPO = Path(__file__).resolve().parents[3]
BOUTIQUE = REPO / "platform" / "manifests" / "boutique"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def manifest_repo(tmp_path):
    """A throwaway git repo holding a copy of platform/manifests/boutique at commit 1.

    Returns (repo_path, commit) where `commit(msg, {name: transform(text)})` edits files and
    commits, returning the new sha."""
    repo = tmp_path / "repo"
    target = repo / "platform" / "manifests" / "boutique"
    target.mkdir(parents=True)
    for f in BOUTIQUE.glob("*.yaml"):
        (target / f.name).write_text(f.read_text())
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")

    def commit(msg: str, edits: dict) -> str:
        for name, fn in edits.items():
            p = target / name
            p.write_text(fn(p.read_text()))
        git(repo, "commit", "-qam", msg)
        return git(repo, "rev-parse", "HEAD")

    return repo, commit
