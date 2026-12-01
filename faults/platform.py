"""Boundary to the rest of the platform: cluster lock, health, sync, run log and ids.

The default implementation uses P0's `verdict_common` package and P1's `make status` / `make sync`.
Both are imported or run lazily, so this package (and its unit tests) work before P0 and P1 land.

Integration contract with P0/P1 (see faults/README.md, "Integration assumptions"):
  * P0's cluster_lock() is re-entrant: it exports VERDICT_CLUSTER_LOCK_HELD (the lock path) so
    `make sync` / `make status` run under our lock don't wait for it again.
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

# Shown to other processes waiting on the lock; never name a variant or mechanism here.
LOCK_LABEL = "platform change"
MAKE_TIMEOUT_S = 900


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
    last_error: str = ""

    def __post_init__(self) -> None:
        self.git = Git(self.repo)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        # P0's cluster_lock checks the context before and after waiting, re-enters when this
        # process (or an ancestor, e.g. the eval runner) already holds it, and exports
        # VERDICT_CLUSTER_LOCK_HELD so `make sync` / `make status` children re-enter too.
        cluster, _, _ = _verdict_common()
        with cluster.cluster_lock(LOCK_LABEL):
            yield

    def _make(self, target: str, cwd: Path, extra_env: dict[str, str] | None = None) -> bool:
        env = {**os.environ, **(extra_env or {})}
        try:
            proc = subprocess.run(
                ["make", "-C", str(cwd), target],
                env=env,
                capture_output=True,
                text=True,
                timeout=MAKE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            self.last_error = f"make {target} timed out after {MAKE_TIMEOUT_S}s"
            return False
        self.last_error = "" if proc.returncode == 0 else (proc.stderr or proc.stdout)[-800:]
        return proc.returncode == 0

    def cluster_healthy(self) -> bool:
        return self._make("status", self.repo)

    def sync(self, worktree: Path) -> bool:
        # The run worktree has no .venv or .tools (both per-checkout and gitignored), so P1's
        # sync would fall back to the system python, which lacks the run-log dependencies.
        # Put this checkout's environment first on PATH rather than linking it in: a symlink
        # isn't covered by the `.venv/` ignore rule and `git add -A` would commit it.
        path = os.pathsep.join(
            [
                str(self.repo / ".venv" / "bin"),
                str(self.repo / ".tools" / "bin"),
                os.environ["PATH"],
            ]
        )
        return self._make("sync", worktree, {"VERDICT_SYNC_WAIT": "0", "PATH": path})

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
