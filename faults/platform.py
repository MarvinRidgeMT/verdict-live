"""Boundary to the rest of the platform: cluster lock, health, sync, run log and ids.

The default implementation uses P0's `verdict_common` package and P1's `make status` / `make sync`.
Both are imported or run lazily, so this package (and its unit tests) work before P0 and P1 land.

Integration contract with P0/P1 (see faults/README.md, "Integration assumptions"):
  * `make sync` and `scripts/with-cluster-lock` run from a process that already holds the cluster
    lock must not wait for it again. We export VERDICT_CLUSTER_LOCK_HELD=1 to signal that.
  * VERDICT_SYNC_WAIT=0 asks sync not to wait for rollouts (stuck-rollout faults never finish).
"""

from __future__ import annotations

import contextlib
import os
import random
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from faults import paths
from faults.gitrepo import Git
from faults.kube import Kube, KubectlKube

LOCK_HELD_ENV = "VERDICT_CLUSTER_LOCK_HELD"


class PlatformNotReady(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime) -> str:
    return ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _verdict_common() -> Any:
    try:
        import verdict_common.cluster as cluster
        import verdict_common.ids as ids
        import verdict_common.runlog as runlog
    except ImportError as exc:  # pragma: no cover - depends on P0 being merged
        raise PlatformNotReady(
            "verdict_common (P0, branch anish/setup) is not on this branch; "
            "merge origin/anish/setup first"
        ) from exc
    return cluster, ids, runlog


@dataclass
class DefaultPlatform:
    repo: Path = field(default_factory=lambda: paths.REPO_ROOT)
    kube: Kube = field(default_factory=KubectlKube)
    rng: random.Random = field(default_factory=random.SystemRandom)
    # Harmless commits added to each run branch before the fault (see engine._background_history).
    background_commits: tuple[int, int] = (5, 15)

    def __post_init__(self) -> None:
        self.git = Git(self.repo)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        cluster, _, _ = _verdict_common()
        cluster.assert_kind_context()
        if os.environ.get(LOCK_HELD_ENV) == "1":
            yield
            return
        with cluster.cluster_lock("python -m faults (inject/clear)"):
            os.environ[LOCK_HELD_ENV] = "1"
            try:
                yield
            finally:
                os.environ.pop(LOCK_HELD_ENV, None)

    def _make(self, target: str, cwd: Path, extra_env: dict[str, str] | None = None) -> bool:
        env = {**os.environ, LOCK_HELD_ENV: "1", **(extra_env or {})}
        proc = subprocess.run(
            ["make", "-C", str(cwd), target], env=env, capture_output=True, text=True, timeout=900
        )
        return proc.returncode == 0

    def cluster_healthy(self) -> bool:
        return self._make("status", self.repo)

    def sync(self, worktree: Path) -> bool:
        return self._make("sync", worktree, {"VERDICT_SYNC_WAIT": "0"})

    def new_run_id(self) -> str:
        _, ids, _ = _verdict_common()
        return ids.new_id("run")

    def runlog(self, run_id: str, tool: str, ok: bool, latency_ms: int, summary: str) -> None:
        _, ids, runlog = _verdict_common()
        runlog.append_runlog(
            self.repo / "runs" / run_id / "runlog.jsonl",
            run_id=run_id,
            incident_id=None,
            component="platform",
            tier="platform",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
            tool=tool,
            args_digest=runlog.args_digest({"tool": tool, "run_id": run_id}),
            ok=ok,
            result_summary=summary[:300],
            evidence_id=ids.new_id("ev"),
        )

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> datetime:
        return utcnow()
