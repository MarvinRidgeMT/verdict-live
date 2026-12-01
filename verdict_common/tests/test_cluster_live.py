"""Smoke tests against the real cluster (make test-live)."""

import pytest


@pytest.mark.live
def test_kind_cluster_fixture_checks_context(kind_cluster: None) -> None:
    pass


@pytest.mark.live
def test_locked_cluster_fixture_holds_lock(locked_cluster: None) -> None:
    pass
