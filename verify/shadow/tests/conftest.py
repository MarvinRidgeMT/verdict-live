"""Shared fixtures: a throwaway Git repo holding a small Online Boutique manifest tree."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "manifests"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A Git repo whose HEAD commit holds the fixture `platform/manifests/` tree."""
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_ROOT, repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-q",
        "-m",
        "baseline manifests",
    )
    return repo


@pytest.fixture
def diff_of(git_repo: Path):
    """`diff_of({path: (old, new)})` returns a real `git diff` for those edits."""
    return lambda edits: make_diff(git_repo, edits)


def make_diff(repo: Path, edits: dict[str, tuple[str, str]]) -> str:
    """Build a real unified diff by editing files in `repo` and asking Git for the diff.

    `edits` maps a repo-relative path to (old substring, new substring). The working
    tree is restored afterwards, so HEAD and the tree stay identical.
    """
    for rel, (old, new) in edits.items():
        path = repo / rel
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise AssertionError(f"{old!r} not found in {rel}")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
    diff = _git(repo, "diff", "--no-color")
    _git(repo, "checkout", "-q", "--", ".")
    return diff
