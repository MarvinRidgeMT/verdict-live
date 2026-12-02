"""Fixtures for verdict_eval tests. Helper modules in this folder are importable by name."""

import sys
from pathlib import Path

import pytest
from verdict_eval import claude_route

sys.path.insert(0, str(Path(__file__).resolve().parent))

from itbench_fixtures import write_scenario  # noqa: E402

TEST_KEY = "test-eval-key"
REAL_READ_API_KEY = claude_route.read_api_key


@pytest.fixture(autouse=True)
def _fake_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The api route reads .secrets/anthropic-eval.key, which tests don't have. Tests that
    check the file reading itself use REAL_READ_API_KEY directly."""
    monkeypatch.setattr(claude_route, "read_api_key", lambda cfg, root: TEST_KEY)


@pytest.fixture(params=["flat", "otel"])
def itbench_scenario(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """The same small incident in each ITBench snapshot format."""
    return write_scenario(tmp_path / "snapshots", fmt=request.param)
