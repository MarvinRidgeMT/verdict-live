"""Fixtures for verdict_eval tests. Helper modules in this folder are importable by name."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from itbench_fixtures import write_scenario  # noqa: E402


@pytest.fixture(params=["flat", "otel"])
def itbench_scenario(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """The same small incident in each ITBench snapshot format."""
    return write_scenario(tmp_path / "snapshots", fmt=request.param)
