"""Run one pipeline step as a subprocess with a hard timeout and its own log file."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from integration.config import REPO_ROOT

OK, FAIL, SKIP = "ok", "fail", "skip"
LOCK_WAIT_MARKER = "[cluster-lock] waiting"
KILL_GRACE_S = 5
NO_OUTPUT = "(no output)"


@dataclass(frozen=True)
class StepResult:
    name: str
    component: str  # who owns what ran, e.g. "agent (Sid)"
    status: str  # ok | fail | skip
    seconds: float
    detail: str
    log: str | None = None
    code: int | None = None  # the command's exit code, when one ran to completion


def skipped(name: str, component: str, reason: str) -> StepResult:
    return StepResult(name, component, SKIP, 0.0, reason)


def short_path(path: Path | str) -> str:
    """Path relative to the working directory when inside it (runs/run-x), else absolute."""
    rel = os.path.relpath(path)
    return str(path) if rel.startswith("..") else rel


def _last_line(log_path: Path) -> str:
    """Last non-empty output line (the first line is the `$ command` header we wrote)."""
    try:
        lines = log_path.read_text(errors="replace").splitlines()[1:]
    except OSError:
        return NO_OUTPUT
    lines = [ln for ln in lines if ln.strip()]
    return lines[-1][:200] if lines else NO_OUTPUT


def wait_or_kill(proc: subprocess.Popen, timeout_s: float) -> int | None:
    """Wait for a process started with start_new_session=True; on timeout kill its whole
    process group (kubectl, uv run children...) and return None."""
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        return None


def kill_group(proc: subprocess.Popen) -> None:
    """Terminate the command and everything it spawned (uv run, kubectl, ...)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=KILL_GRACE_S)
            return
        except subprocess.TimeoutExpired:
            continue


def _lock_hint(log_path: Path) -> str:
    try:
        waiting = LOCK_WAIT_MARKER in log_path.read_text(errors="replace")
    except OSError:
        return ""
    if not waiting:
        return ""
    return (
        "; it was waiting for the cluster lock this E2E holds: the command must skip "
        "locking when VERDICT_CLUSTER_LOCK_HELD is set"
    )


def run_command(
    name: str,
    component: str,
    argv: list[str],
    timeout_s: float,
    log_path: Path,
    env: dict[str, str] | None = None,
    cwd: Path = REPO_ROOT,
    ok_codes: frozenset[int] = frozenset({0}),
) -> StepResult:
    """Run argv; stdout+stderr go to log_path. An exit code outside ok_codes, or a timeout,
    is a failure."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"$ {shlex.join(argv)}\n")
        log.flush()
        try:
            proc = subprocess.Popen(
                argv, stdout=log, stderr=subprocess.STDOUT, cwd=cwd, env=env, start_new_session=True
            )
        except OSError as exc:
            return StepResult(
                name,
                component,
                FAIL,
                0.0,
                f"{component}: cannot run {argv[0]}: {exc}",
                str(log_path),
            )
        code = wait_or_kill(proc, timeout_s)
        if code is None:
            seconds = time.monotonic() - start
            detail = (
                f"{component} timed out after {timeout_s:g}s and was killed"
                f"{_lock_hint(log_path)}; log: {short_path(log_path)}"
            )
            return StepResult(name, component, FAIL, seconds, detail, str(log_path))
    seconds = time.monotonic() - start
    if code not in ok_codes:
        detail = f"{component} exited {code}: {_last_line(log_path)}; log: {short_path(log_path)}"
        return StepResult(name, component, FAIL, seconds, detail, str(log_path), code)
    last = _last_line(log_path)
    return StepResult(
        name,
        component,
        OK,
        seconds,
        "done (no output)" if last == NO_OUTPUT else last,
        str(log_path),
        code,
    )
