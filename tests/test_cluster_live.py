"""Smoke test against the real cluster (make test-live)."""

import pytest

from verdict_common.cluster import assert_kind_context


@pytest.mark.live
def test_current_context_is_kind_verdict() -> None:
    assert_kind_context()
