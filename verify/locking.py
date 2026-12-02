"""The cluster lock for verify's writes: verdict_common.cluster.cluster_lock, which checks
the kind-verdict context, pins KUBECONFIG, and is re-entrant (the eval holds the lock for a
whole incident and the agent calls `python -m verify apply-and-check` inside it; nested
calls and child processes see VERDICT_CLUSTER_LOCK_HELD and re-enter instead of waiting).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

HELD_ENV = "VERDICT_CLUSTER_LOCK_HELD"


@contextmanager
def held_cluster_lock(holder: str) -> Iterator[None]:
    from verdict_common.cluster import cluster_lock

    with cluster_lock(holder):
        yield
