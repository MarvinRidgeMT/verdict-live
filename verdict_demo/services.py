"""Background services for the demo: start with a pidfile and log, wait for health, stop.

Each service runs in its own session (process group), so stopping it also stops children
such as the `uv run` / `make` wrappers. Pidfiles and logs live in runs/_services/.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from verdict_demo.config import Service

STARTUP_GRACE_S = 3.0
HEALTH_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 10.0


def pidfile(services_dir: Path, name: str) -> Path:
    return services_dir / f"{name}.pid"


def logfile(services_dir: Path, name: str) -> Path:
    return services_dir / f"{name}.log"


def read_pid(services_dir: Path, name: str) -> int | None:
    path = pidfile(services_dir, name)
    try:
        return int(path.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _alive_group_leader(pid: int) -> bool:
    """True if `pid` is alive and still leads its own process group (i.e. is ours)."""
    try:
        os.kill(pid, 0)
        return os.getpgid(pid) == pid
    except (ProcessLookupError, PermissionError):
        return False


def is_running(services_dir: Path, name: str) -> bool:
    pid = read_pid(services_dir, name)
    return pid is not None and _alive_group_leader(pid)


def _healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:  # noqa: S310 (local URL)
            return 200 <= response.status < 400
    except (urllib.error.URLError, OSError):
        return False


def start(services_dir: Path, service: Service, env: dict, cwd: Path | None = None) -> str:
    """Start a service in the background. Returns a short status string; raises on failure.

    `cwd` defaults to the current directory (a cluster slot's service runs in its checkout).
    """
    services_dir.mkdir(parents=True, exist_ok=True)
    if is_running(services_dir, service.name):
        return f"already running (pid {read_pid(services_dir, service.name)})"
    log_path = logfile(services_dir, service.name)
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(  # noqa: S603 (fixed argv from config, no shell)
            list(service.cmd),
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=str(cwd) if cwd is not None else None,
            start_new_session=True,
        )
    pidfile(services_dir, service.name).write_text(f"{proc.pid}\n")
    _wait_until_up(proc, service, log_path)
    return f"started (pid {proc.pid}, log {log_path})"


def _wait_until_up(proc: subprocess.Popen, service: Service, log_path: Path) -> None:
    deadline = time.monotonic() + (HEALTH_TIMEOUT_S if service.health_url else STARTUP_GRACE_S)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"{service.name} exited with code {proc.returncode} during startup; see {log_path}"
            )
        if service.health_url and _healthy(service.health_url):
            return
        time.sleep(0.5)
    if service.health_url:
        raise RuntimeError(
            f"{service.name} did not answer {service.health_url} within "
            f"{HEALTH_TIMEOUT_S:.0f}s; see {log_path}"
        )


def stop(services_dir: Path, name: str) -> str:
    """Stop a service started by `start`. Safe to call when it is not running."""
    pid = read_pid(services_dir, name)
    path = pidfile(services_dir, name)
    if pid is None or not _alive_group_leader(pid):
        path.unlink(missing_ok=True)
        return "not running"
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        _reap(pid)
        if not _alive_group_leader(pid):
            break
        time.sleep(0.2)
    if _alive_group_leader(pid):
        os.killpg(pid, signal.SIGKILL)
    _reap(pid)
    path.unlink(missing_ok=True)
    return f"stopped (pid {pid})"


def _reap(pid: int) -> None:
    """Collect the exit status if the process was our child, so it is not left a zombie."""
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
