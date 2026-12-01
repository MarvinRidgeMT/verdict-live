"""Repo-wide pytest config.

- Tests marked `live` run only when RUN_LIVE=1 (`make test-live`).
- `kind_cluster`: for live tests that only read the cluster; fails unless the context is
  kind-verdict.
- `locked_cluster`: for live tests that change the cluster; also holds the cluster lock
  for the duration of the test, so parallel sessions can't collide.
"""

import os
from collections.abc import Iterator

import pytest

from verdict_common.cluster import assert_kind_context, cluster_lock


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip_live = pytest.mark.skip(reason="needs the kind-verdict cluster; set RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture
def kind_cluster() -> None:
    assert_kind_context()


@pytest.fixture
def locked_cluster(request: pytest.FixtureRequest) -> Iterator[None]:
    with cluster_lock(f"pytest {request.node.nodeid}"):
        assert_kind_context()
        yield
