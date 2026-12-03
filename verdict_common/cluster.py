"""Kube-context guard and the exclusive cluster lock.

Standard library only (and Python 3.9 compatible) so scripts/with-cluster-lock can run
it with whatever python3 is on the machine.

    from verdict_common.cluster import cluster_lock

    with cluster_lock("faults inject"):
        ...  # change the cluster

While the lock is held:
- the kube context has been checked to be this slot's (kind-verdict by default; see
  kube_context()), before waiting and after;
- KUBECONFIG points at a private copy holding only that context, so another session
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
import re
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

# Cluster slots (docs/platform/multi-cluster.md). One knob per slot: VERDICT_CLUSTER picks the
# kind cluster (default "verdict") and VERDICT_PORT_OFFSET shifts every host port (slot n uses
# 100*(n-1)). A slot's worktree holds them in .env.cluster, which load_slot_env() reads.
# With neither set, everything is the single-cluster default below.
DEFAULT_CLUSTER = "verdict"
EXPECTED_CONTEXT = "kind-verdict"  # the default slot's context
DEFAULT_LOCK_PATH = "/tmp/verdict-cluster.lock"  # the default slot's lock
CLUSTER_ENV = "VERDICT_CLUSTER"
PORT_OFFSET_ENV = "VERDICT_PORT_OFFSET"
SLOT_ENV_FILE = ".env.cluster"
SLOT_ENV_KEYS = (CLUSTER_ENV, PORT_OFFSET_ENV, "KUBECONFIG")
SLOT_PORT_STEP = 100
MAX_PORT_OFFSET = 900
_CLUSTER_NAME_RE = re.compile(r"verdict(-[0-9])?")
_CONTEXT_RE = re.compile(r"kind-verdict(-[0-9])?")
# Every host port the platform publishes or listens on. scripts/cluster-env mirrors this table
# (verdict_common/tests/test_cluster_slots.py checks they agree).
BASE_HOST_PORTS = (
    ("frontend", 8080),
    ("prometheus", 9090),
    ("alertmanager", 9093),
    ("jaeger", 16686),
    ("otlp_grpc", 4317),
    ("otlp_http", 4318),
    ("incident", 9095),  # incident receiver; Alertmanager's webhook points here
    ("approval", 8787),  # agent.gate.approve_server
)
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


# --- slot ----------------------------------------------------------------------------


def load_slot_env(root: Path) -> dict[str, str]:
    """Fill unset VERDICT_CLUSTER / VERDICT_PORT_OFFSET / KUBECONFIG from `root/.env.cluster`.

    Values already in the environment win (a pinned KUBECONFIG is never replaced). Other keys
    in the file are ignored. Returns what was set.
    """
    path = Path(root) / SLOT_ENV_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    loaded: dict[str, str] = {}
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if not sep or key not in SLOT_ENV_KEYS or os.environ.get(key):
            continue
        os.environ[key] = value.strip()
        loaded[key] = value.strip()
    return loaded


def cluster_name() -> str:
    name = os.environ.get(CLUSTER_ENV) or DEFAULT_CLUSTER  # empty counts as unset, as in shell
    if not _CLUSTER_NAME_RE.fullmatch(name):
        raise ValueError(f"{CLUSTER_ENV} must be 'verdict' or 'verdict-<digit>', got {name!r}")
    return name


def kube_context() -> str:
    """The one kube context this process may act on: kind-<VERDICT_CLUSTER>."""
    return f"kind-{cluster_name()}"


def context_allowed(context: str) -> bool:
    """The allowlist: kind-verdict or kind-verdict-<digit>, nothing else."""
    return bool(_CONTEXT_RE.fullmatch(context))


def port_offset() -> int:
    raw = os.environ.get(PORT_OFFSET_ENV) or "0"
    if not raw.isdigit() or int(raw) > MAX_PORT_OFFSET:
        raise ValueError(f"{PORT_OFFSET_ENV} must be an integer 0..{MAX_PORT_OFFSET}, got {raw!r}")
    return int(raw)


INCIDENT_PORT_ENV = "INCIDENT_WEBHOOK_PORT"


def host_port(name: str) -> int:
    """Host port for `name` (see BASE_HOST_PORTS) in this slot. KeyError if unknown.

    INCIDENT_WEBHOOK_PORT still overrides the receiver port in the default slot (as before);
    an extra slot ignores it, so an inherited value can never point a slot's Alertmanager at
    another slot's receiver. scripts/cluster-env applies the same rule."""
    port = dict(BASE_HOST_PORTS)[name] + port_offset()
    override = os.environ.get(INCIDENT_PORT_ENV)
    if name == "incident" and override and cluster_name() == DEFAULT_CLUSTER:
        if not override.isdigit():
            raise ValueError(f"{INCIDENT_PORT_ENV} must be a port number, got {override!r}")
        return int(override)
    return port


def slot_url(url: str) -> str:
    """Shift a configured loopback URL on one of the base host ports into this slot.

    Config files (agent/config.yaml, integration/config.yaml) name the default slot's
    ports; this keeps them unchanged and still reaches the right slot. Any other URL, and
    every URL in the default slot, comes back as is.
    """
    from urllib.parse import urlsplit, urlunsplit

    offset = port_offset()
    if not offset:
        return url
    parts = urlsplit(url)
    if parts.hostname not in ("127.0.0.1", "localhost") or parts.port is None:
        return url
    if parts.port not in dict(BASE_HOST_PORTS).values():
        return url
    netloc = f"{parts.hostname}:{parts.port + offset}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def slot_cluster_name(slot: int) -> str:
    if not 1 <= slot <= 9:
        raise ValueError(f"slot must be 1..9, got {slot}")
    return DEFAULT_CLUSTER if slot == 1 else f"{DEFAULT_CLUSTER}-{slot}"


def slot_offset(slot: int) -> int:
    slot_cluster_name(slot)  # validates
    return SLOT_PORT_STEP * (slot - 1)


load_slot_env(Path(__file__).resolve().parents[1])


# --- context -------------------------------------------------------------------------


def assert_kind_context() -> None:
    """Raise ClusterContextError unless `kubectl config current-context` is this slot's
    context (kind-verdict by default)."""
    try:
        expected = kube_context()
    except ValueError as exc:
        raise ClusterContextError(str(exc)) from exc
    if not context_allowed(expected):  # unreachable while cluster_name() validates; kept as a guard
        raise ClusterContextError(f"refusing: context {expected!r} is not allowlisted")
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
    context = kube_context()
    command = ["kubectl", "config", "view", "--minify", "--flatten", "--context", context]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClusterContextError(f"could not run kubectl config view: {exc}") from exc
    if result.returncode != 0 or not result.stdout.strip():
        detail = result.stderr.strip() or "empty output"
        raise ClusterContextError(f"could not extract the {context} kubeconfig: {detail}")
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
    """VERDICT_CLUSTER_LOCK if set, else one lock per cluster (the default slot keeps
    /tmp/verdict-cluster.lock)."""
    explicit = os.environ.get(LOCK_PATH_ENV)
    if explicit:
        return os.path.abspath(explicit)
    name = cluster_name()
    if name == DEFAULT_CLUSTER:
        return DEFAULT_LOCK_PATH
    return f"/tmp/verdict-cluster-{name}.lock"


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
