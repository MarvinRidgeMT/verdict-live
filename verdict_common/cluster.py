"""Kube-context guard and the exclusive cluster lock.

Standard library only (and Python 3.9 compatible) so scripts/with-cluster-lock can run
it with whatever python3 is on the machine.

    from verdict_common.cluster import assert_kind_context, cluster_lock

    with cluster_lock("faults inject"):
        assert_kind_context()
        ...  # change the cluster

CLI (used by scripts/with-cluster-lock):
    python -m verdict_common.cluster check
    python -m verdict_common.cluster run -- <command...>
"""

from __future__ import annotations

import fcntl
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

EXPECTED_CONTEXT = "kind-verdict"
DEFAULT_LOCK_PATH = "/tmp/verdict-cluster.lock"
LOCK_PATH_ENV = "VERDICT_CLUSTER_LOCK"
LOCK_TIMEOUT_ENV = "VERDICT_LOCK_TIMEOUT_S"
DEFAULT_TIMEOUT_S = 30 * 60
POLL_INTERVAL_S = 1.0
WAIT_REPORT_EVERY_S = 30.0

EXIT_WRONG_CONTEXT = 2
EXIT_USAGE = 64
EXIT_LOCK_TIMEOUT = 75  # EX_TEMPFAIL

_CONTEXT_CHECK = Path(__file__).resolve().parents[1] / "scripts" / "cluster-context-check"


class ClusterContextError(RuntimeError):
    """The current kube context is not kind-verdict."""


class ClusterLockTimeout(TimeoutError):
    """The cluster lock was not acquired in time."""


def assert_kind_context() -> None:
    """Raise ClusterContextError unless `kubectl config current-context` is kind-verdict."""
    try:
        result = subprocess.run(
            [str(_CONTEXT_CHECK)], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClusterContextError(f"could not run {_CONTEXT_CHECK}: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise ClusterContextError(detail)


def lock_path() -> str:
    return os.environ.get(LOCK_PATH_ENV, DEFAULT_LOCK_PATH)


def default_timeout_s() -> float:
    return float(os.environ.get(LOCK_TIMEOUT_ENV, DEFAULT_TIMEOUT_S))


def _read_holder(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
    return text or "unknown"


def _report_wait(holder: str, waited_s: float) -> None:
    print(
        f"[cluster-lock] waiting ({waited_s:.0f}s) for lock held by: {holder}",
        file=sys.stderr,
        flush=True,
    )


def _acquire(fd: int, path: str, timeout_s: float, on_wait: Callable[[str, float], None]) -> None:
    start = time.monotonic()
    next_report = 0.0
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            pass
        waited = time.monotonic() - start
        if waited >= next_report:
            on_wait(_read_holder(path), waited)
            next_report = waited + WAIT_REPORT_EVERY_S
        if waited >= timeout_s:
            raise ClusterLockTimeout(
                f"cluster lock {path} still held by {_read_holder(path)} after {timeout_s:.0f}s"
            )
        time.sleep(min(POLL_INTERVAL_S, max(timeout_s - waited, 0.01)))


@contextmanager
def cluster_lock(
    holder: str | None = None,
    timeout_s: float | None = None,
    on_wait: Callable[[str, float], None] = _report_wait,
) -> Iterator[None]:
    """Hold the exclusive cluster lock for the duration of the block.

    `holder` describes what holds the lock; waiters print it. The lock is released
    when the block exits, or when the process dies.
    """
    path = lock_path()
    timeout = default_timeout_s() if timeout_s is None else timeout_s
    description = f"pid={os.getpid()} {holder or shlex.join(sys.argv)}"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        _acquire(fd, path, timeout, on_wait)
        os.ftruncate(fd, 0)
        os.pwrite(fd, (description + "\n").encode("utf-8"), 0)
        try:
            yield
        finally:
            os.ftruncate(fd, 0)
    finally:
        os.close(fd)  # closing the descriptor releases the flock


def _exit_code(returncode: int) -> int:
    # A child killed by signal N reports -N; shells report 128+N.
    return 128 - returncode if returncode < 0 else returncode


def run_locked(command: list[str]) -> int:
    """Run `command` under the cluster lock, re-checking the context once the lock is held."""
    try:
        with cluster_lock(shlex.join(command)):
            assert_kind_context()
            try:
                return _exit_code(subprocess.run(command, check=False).returncode)
            except FileNotFoundError:
                print(f"[cluster-lock] command not found: {command[0]}", file=sys.stderr)
                return 127
    except ClusterContextError as exc:
        print(exc, file=sys.stderr)
        return EXIT_WRONG_CONTEXT
    except ClusterLockTimeout as exc:
        print(f"[cluster-lock] {exc}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    except KeyboardInterrupt:
        return 130


def main(argv: list[str]) -> int:
    if argv[:1] == ["check"]:
        try:
            assert_kind_context()
        except ClusterContextError as exc:
            print(exc, file=sys.stderr)
            return EXIT_WRONG_CONTEXT
        return 0
    if argv[:1] == ["run"]:
        command = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        if command:
            return run_locked(command)
    print("usage: python -m verdict_common.cluster {check | run -- <command...>}", file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
