"""Re-entrant wrapper around verdict_common.cluster.cluster_lock.

flock is per open file, so a child process that takes the lock again while its parent
holds it waits forever. The eval harness holds the lock for a whole incident and the
agent calls `python -m verify apply-and-check` inside it, so verify must not deadlock.
Whoever takes the lock here exports VERDICT_CLUSTER_LOCK_HELD; a process that inherits
it trusts its parent and skips acquiring. (Requested upstream in docs/platform/requests.md.)
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

HELD_ENV = "VERDICT_CLUSTER_LOCK_HELD"


@contextmanager
def held_cluster_lock(holder: str) -> Iterator[None]:
    if os.environ.get(HELD_ENV):
        yield
        return
    from verdict_common.cluster import assert_kind_context, cluster_lock, lock_path

    with cluster_lock(holder):
        assert_kind_context()
        # Same value anish/lock-fixes uses (the lock path), so children that call
        # scripts/with-cluster-lock see the lock as already held by their parent.
        os.environ[HELD_ENV] = os.path.abspath(lock_path())
        try:
            yield
        finally:
            os.environ.pop(HELD_ENV, None)
