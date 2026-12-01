"""Kube-context guard and the exclusive cluster lock.

Standard library only (and Python 3.9 compatible) so scripts/with-cluster-lock can run
it with whatever python3 is on the machine.

    from verdict_common.cluster import cluster_lock

    with cluster_lock("faults inject"):
        ...  # change the cluster

While the lock is held:
- the kube context has been checked to be kind-verdict (before waiting and after);
- KUBECONFIG points at a private copy holding only kind-verdict, so another session
  switching the global context can't redirect this work;
- VERDICT_CLUSTER_LOCK_HELD is set, so nested cluster_lock() calls and child processes
  that run scripts/with-cluster-lock re-enter instead of deadlocking.

The holder description that waiters see is `pid=<n> <label>`. The label defaults to the
program name, never its arguments (they may carry fault names). Pass `holder=` or set
VERDICT_LOCK_LABEL to say more, using opaque IDs only.

CLI (used by scripts/with-cluster-lock):
    python -m verdict_common.cluster check
    python -m verdict_common.cluster run -- <command...>
"""

from __future__ import annotations

import fcntl
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

EXPECTED_CONTEXT = "kind-verdict"
DEFAULT_LOCK_PATH = "/tmp/verdict-cluster.lock"
LOCK_PATH_ENV = "VERDICT_CLUSTER_LOCK"
LOCK_TIMEOUT_ENV = "VERDICT_LOCK_TIMEOUT_S"
LOCK_HELD_ENV = "VERDICT_CLUSTER_LOCK_HELD"
LOCK_LABEL_ENV = "VERDICT_LOCK_LABEL"
KUBECONFIG_ENV = "KUBECONFIG"
KUBECONFIG_PREFIX = "verdict-kubeconfig-"  # + "<pid>-<random>.yaml" in the temp dir
DEFAULT_TIMEOUT_S = 30 * 60
POLL_INTERVAL_S = 1.0
WAIT_REPORT_EVERY_S = 30.0
KUBECTL_TIMEOUT_S = 30
# Ctrl-C already reaches the child (same process group), so only these are forwarded.
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGHUP)

EXIT_ERROR = 1
EXIT_WRONG_CONTEXT = 2
EXIT_USAGE = 64
EXIT_LOCK_TIMEOUT = 75  # EX_TEMPFAIL
EXIT_NOT_EXECUTABLE = 126
EXIT_NOT_FOUND = 127

_CONTEXT_CHECK = Path(__file__).resolve().parents[1] / "scripts" / "cluster-context-check"


class ClusterContextError(RuntimeError):
    """The current kube context is not kind-verdict."""


class ClusterLockError(RuntimeError):
    """The lock file can't be used safely."""


class ClusterLockTimeout(TimeoutError):
    """The cluster lock was not acquired in time."""


# --- context -------------------------------------------------------------------------


def assert_kind_context() -> None:
    """Raise ClusterContextError unless `kubectl config current-context` is kind-verdict."""
    try:
        result = subprocess.run(
            [str(_CONTEXT_CHECK)],
            capture_output=True,
            text=True,
            timeout=KUBECTL_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClusterContextError(f"could not run {_CONTEXT_CHECK}: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise ClusterContextError(detail)


def _minified_kubeconfig() -> str:
    command = ["kubectl", "config", "view", "--minify", "--flatten", "--context", EXPECTED_CONTEXT]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClusterContextError(f"could not run kubectl config view: {exc}") from exc
    if result.returncode != 0 or not result.stdout.strip():
        detail = result.stderr.strip() or "empty output"
        raise ClusterContextError(f"could not extract the {EXPECTED_CONTEXT} kubeconfig: {detail}")
    return result.stdout


@contextmanager
def _env_var(name: str, value: str) -> Iterator[None]:
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _sweep_stale_kubeconfigs() -> None:
    """Delete pinned kubeconfigs left by holders that were killed before cleaning up."""
    for path in Path(tempfile.gettempdir()).glob(f"{KUBECONFIG_PREFIX}*.yaml"):
        pid_text = path.name[len(KUBECONFIG_PREFIX) :].split("-", 1)[0]
        if pid_text.isdigit() and not _pid_alive(int(pid_text)):
            try:
                path.unlink()
            except OSError:
                pass


@contextmanager
def _pinned_kubeconfig() -> Iterator[str]:
    """Point KUBECONFIG at a private (0600) copy holding only kind-verdict."""
    _sweep_stale_kubeconfigs()
    text = _minified_kubeconfig()
    fd, path = tempfile.mkstemp(prefix=f"{KUBECONFIG_PREFIX}{os.getpid()}-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        with _env_var(KUBECONFIG_ENV, path):
            yield path
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


# --- lock ----------------------------------------------------------------------------


def lock_path() -> str:
    return os.path.abspath(os.environ.get(LOCK_PATH_ENV, DEFAULT_LOCK_PATH))


def default_timeout_s() -> float:
    raw = os.environ.get(LOCK_TIMEOUT_ENV)
    if raw is None:
        return float(DEFAULT_TIMEOUT_S)
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{LOCK_TIMEOUT_ENV} must be a number of seconds, got {raw!r}") from None


def _default_label() -> str:
    return Path(sys.argv[0]).name or "python"


def _open_lock_file(path: str) -> int:
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ClusterLockError(f"cannot open lock file {path}: {exc}") from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ClusterLockError(f"lock file {path} is not a regular file")
    return fd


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
) -> Iterator[int | None]:
    """Hold the exclusive cluster lock, on a verified kind-verdict context, for the block.

    Yields the lock's file descriptor, or None when re-entering a lock that this process
    or an ancestor already holds. Raises ClusterContextError on the wrong context and
    ClusterLockTimeout if the lock isn't free within `timeout_s` (default 30 minutes).
    """
    path = lock_path()
    if os.environ.get(LOCK_HELD_ENV) == path:
        yield None
        return
    timeout = default_timeout_s() if timeout_s is None else timeout_s
    assert_kind_context()  # fail fast, before waiting
    fd = _open_lock_file(path)
    try:
        _acquire(fd, path, timeout, on_wait)
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"pid={os.getpid()} {holder or _default_label()}\n".encode(), 0)
        try:
            assert_kind_context()  # the context may have changed while waiting
            with _pinned_kubeconfig(), _env_var(LOCK_HELD_ENV, path):
                yield fd
        finally:
            os.ftruncate(fd, 0)
    finally:
        os.close(fd)  # releases the flock unless a child still holds an inherited copy


# --- running a command under the lock ------------------------------------------------


def _exit_code(returncode: int) -> int:
    # A child killed by signal N reports -N; shells report 128+N.
    return 128 - returncode if returncode < 0 else returncode


def _wait_forwarding_signals(child: subprocess.Popen) -> int:
    in_main_thread = threading.current_thread() is threading.main_thread()
    previous = {}
    if in_main_thread:
        for sig in FORWARDED_SIGNALS:
            previous[sig] = signal.signal(sig, lambda signum, _frame: child.send_signal(signum))
    try:
        while True:
            try:
                return _exit_code(child.wait())
            except KeyboardInterrupt:
                continue  # Ctrl-C reached the child too; keep the lock until it exits
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _run_child(command: list[str], lock_fd: int | None) -> int:
    # The child inherits the lock descriptor, so the lock stays held while it runs even
    # if this wrapper is killed outright.
    pass_fds = () if lock_fd is None else (lock_fd,)
    try:
        child = subprocess.Popen(command, pass_fds=pass_fds)
    except FileNotFoundError:
        print(f"[cluster-lock] command not found: {command[0]}", file=sys.stderr)
        return EXIT_NOT_FOUND
    except PermissionError:
        print(f"[cluster-lock] command not executable: {command[0]}", file=sys.stderr)
        return EXIT_NOT_EXECUTABLE
    return _wait_forwarding_signals(child)


def run_locked(command: list[str], label: str | None = None) -> int:
    """Run `command` under the cluster lock with a pinned kubeconfig; return its exit code."""
    holder = label or os.environ.get(LOCK_LABEL_ENV) or Path(command[0]).name
    try:
        with cluster_lock(holder) as lock_fd:
            return _run_child(command, lock_fd)
    except ClusterContextError as exc:
        print(exc, file=sys.stderr)
        return EXIT_WRONG_CONTEXT
    except ClusterLockTimeout as exc:
        print(f"[cluster-lock] {exc}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    except ValueError as exc:
        print(f"[cluster-lock] {exc}", file=sys.stderr)
        return EXIT_USAGE
    except ClusterLockError as exc:
        print(f"[cluster-lock] {exc}", file=sys.stderr)
        return EXIT_ERROR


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
