"""Shared fixtures for verdict_eval tests."""

import pytest
from verdict_eval import claude_route

TEST_KEY = "test-eval-key"
REAL_READ_API_KEY = claude_route.read_api_key


@pytest.fixture(autouse=True)
def _fake_api_key(request, monkeypatch):
    """The api route reads .secrets/anthropic-eval.key, which tests don't have. Tests that
    check the file reading itself use REAL_READ_API_KEY directly."""
    monkeypatch.setattr(claude_route, "read_api_key", lambda cfg, root: TEST_KEY)
