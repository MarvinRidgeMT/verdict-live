"""Fixtures for verdict_eval tests. Helper modules in this folder are importable by name."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from itbench_fixtures import write_scenario  # noqa: E402


@pytest.fixture
def itbench_scenario(tmp_path: Path) -> Path:
    return write_scenario(tmp_path / "snapshots")
