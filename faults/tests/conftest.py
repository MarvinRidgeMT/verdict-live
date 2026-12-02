"""Fixtures for fault-suite unit tests. The fakes themselves live in faults/testing.py.

`live` tests are skipped unless RUN_LIVE=1 (root conftest.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from faults.testing import FakePlatform, make_repo


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo")


@pytest.fixture
def platform(repo: Path) -> FakePlatform:
    return FakePlatform(repo).baseline()


@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    return tmp_path / "runs"
