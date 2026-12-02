"""Fixtures for gate tests: a throwaway Git repo holding the real platform/manifests."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from agent.gate.testkit import EditMap, git, make_diff

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFESTS = REPO_ROOT / "platform" / "manifests"


@pytest.fixture(scope="session")
def _template_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("manifests-template")
    shutil.copytree(MANIFESTS, repo / "platform" / "manifests")
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "manifests")
    return repo


@pytest.fixture
def repo(_template_repo: Path, tmp_path: Path) -> Path:
    dest = tmp_path / "repo"
    shutil.copytree(_template_repo, dest)
    return dest


@pytest.fixture
def diff_of(repo: Path) -> Callable[[EditMap], str]:
    return lambda edits: make_diff(repo, edits)
