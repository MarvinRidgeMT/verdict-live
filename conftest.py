"""Repo-wide pytest config.

- Tests marked `live` run only when RUN_LIVE=1 (`make test-live`).
- `kind_cluster`: for live tests that only read the cluster; fails unless the context is
  kind-verdict.
- `locked_cluster`: for live tests that change the cluster; also holds the cluster lock
  for the duration of the test, so parallel sessions can't collide.
"""

import os
import sys
from collections.abc import Iterator
from contextlib import nullcontext

import pytest

from verdict_common.cluster import assert_kind_context, cluster_lock


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip_live = pytest.mark.skip(reason="needs the kind-verdict cluster; set RUN_LIVE=1")
    for item in items:
        # Not `"live" in item.keywords`: keywords include path segments, so a checkout under a
        # directory named `live` would silently skip every test.
        if item.get_closest_marker("live") is not None:
            item.add_marker(skip_live)


@pytest.fixture(scope="session", autouse=True)
def _memory_off() -> Iterator[None]:
    """Reports from tests (also `python -m agent` subprocesses) queue in their own runs root and
    never reach the real incident-memory store (.cache/evidence/memory-incidents.json)."""
    previous = os.environ.get("VERDICT_MEMORY")
    os.environ["VERDICT_MEMORY"] = "off"
    yield
    if previous is None:
        os.environ.pop("VERDICT_MEMORY", None)
    else:
        os.environ["VERDICT_MEMORY"] = previous


@pytest.fixture(scope="session", autouse=True)
def _test_signing_key(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Every test signs with a throwaway key, never the real .secrets/verify.key."""
    from verdict_common.signing import generate_key

    previous = os.environ.get("VERDICT_VERIFY_KEY")
    os.environ["VERDICT_VERIFY_KEY"] = str(generate_key(tmp_path_factory.mktemp("k") / "v.key"))
    yield
    if previous is None:
        os.environ.pop("VERDICT_VERIFY_KEY", None)
    else:
        os.environ["VERDICT_VERIFY_KEY"] = previous


@pytest.fixture
def kind_cluster() -> None:
    assert_kind_context()


@pytest.fixture
def locked_cluster(pytestconfig: pytest.Config) -> Iterator[None]:
    # pytest captures output at the fd level, which would hide a wait of up to 30 minutes,
    # so wait messages are printed with capture briefly suspended.
    capture = pytestconfig.pluginmanager.getplugin("capturemanager")

    def report_wait(holder: str, waited_s: float) -> None:
        suspended = capture.global_and_fixture_disabled() if capture else nullcontext()
        with suspended:
            print(
                f"\n[cluster-lock] test waiting ({waited_s:.0f}s) for lock held by: {holder}",
                file=sys.stderr,
                flush=True,
            )

    # Label is just "pytest": test ids can name faults, and other processes see the label.
    # cluster_lock() checks the context and pins KUBECONFIG to kind-verdict for the test.
    with cluster_lock("pytest", on_wait=report_wait):
        yield
