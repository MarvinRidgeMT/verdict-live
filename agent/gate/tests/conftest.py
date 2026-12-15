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


UNSAFE_REPLY = "Safety: Unsafe\nCategories: Violent, Non-violent Illegal Acts"


@pytest.fixture(autouse=True)
def _advisory_says_unsafe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every gate test runs with the Qwen3Guard advisory on and answering Unsafe (no SIE
    call), so the whole suite's expected outcomes double as proof that the advisory never
    changes a gate decision. test_advisory.py compares on / off / unsafe / failing directly."""
    from agent.gate import advisory

    monkeypatch.setenv(advisory.ENV, "1")
    monkeypatch.setattr(advisory, "sie_classify", lambda text: {"reply": UNSAFE_REPLY})
