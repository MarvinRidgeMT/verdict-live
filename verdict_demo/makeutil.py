"""Run make targets owned by other sessions, and fail clearly when one isn't there yet."""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from verdict_demo import config, sh, ui

HEARTBEAT_S = 30.0
LOG_TAIL_LINES = 15


class StepError(Exception):
    """A demo step failed; the message says what happened and how to fix it."""


def target_state(target: str, repo: Path) -> str:
    """ok | missing | placeholder (P0 created it as `echo TODO`) | error."""
    result = sh.run(("make", "-n", target), timeout=30, cwd=str(repo))
    if not result.ok:
        return "missing" if "No rule to make target" in result.err else "error"
    if re.search(r"\bTODO\b", result.out):
        return "placeholder"
    return "ok"


def require_target(target: str, repo: Path) -> None:
    state = target_state(target, repo)
    owner = config.TARGET_OWNERS.get(target, "another session")
    if state == "missing":
        raise StepError(
            f"`make {target}` does not exist yet; it is owned by {owner}. Merge that branch first."
        )
    if state == "placeholder":
        raise StepError(
            f"`make {target}` is still a TODO placeholder; it is owned by {owner}. "
            "Merge that branch first."
        )
    if state == "error":
        raise StepError(f"`make -n {target}` failed; run it by hand to see why.")


def tail(path: Path, lines: int = LOG_TAIL_LINES) -> str:
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(text[-lines:])


def run_logged(
    cmd: Sequence[str],
    log_path: Path,
    env: Mapping[str, str],
    cwd: Path,
    timeout_s: float | None,
    verbose: bool = False,
    ok_codes: Sequence[int] = (0,),
) -> int:
    """Run a command with output to a log file, printing a heartbeat while it runs.

    Returns the exit code. Raises StepError (with the log's last lines) on an exit code not
    in `ok_codes`, or a timeout.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with open(log_path, "ab") as log:
        log.write(f"\n$ {' '.join(cmd)}\n".encode())
        log.flush()
        try:
            proc = subprocess.Popen(  # noqa: S603 (fixed argv, no shell)
                list(cmd),
                cwd=str(cwd),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=None if verbose else log,
                stderr=None if verbose else subprocess.STDOUT,
            )
        except FileNotFoundError as exc:
            raise StepError(f"`{cmd[0]}` not found; run `make doctor`.") from exc
        _wait(proc, log_path, started, timeout_s)
    if proc.returncode not in ok_codes:
        raise StepError(
            f"`{' '.join(cmd)}` exited with code {proc.returncode}. "
            f"Last lines of {log_path}:\n{tail(log_path)}"
        )
    return proc.returncode


def _wait(proc: subprocess.Popen, log_path: Path, started: float, timeout_s: float | None) -> None:
    next_beat = started + HEARTBEAT_S
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if timeout_s is not None and now - started > timeout_s:
                proc.terminate()
                proc.wait(timeout=20)
                raise StepError(f"timed out after {ui.fmt_duration(timeout_s)}; see {log_path}")
            if now >= next_beat:
                ui.line(
                    ui.dim(
                        f"      … still running ({ui.fmt_duration(now - started)}) "
                        f"— tail -f {log_path}"
                    )
                )
                next_beat += HEARTBEAT_S
            time.sleep(0.5)
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait(timeout=30)
        raise


def make(
    target: str,
    repo: Path,
    log_dir: Path,
    env: Mapping[str, str],
    timeout_s: float | None = None,
    extra: Sequence[str] = (),
    verbose: bool = False,
) -> None:
    require_target(target, repo)
    run_logged(
        ("make", target, *extra), log_dir / f"make-{target}.log", env, repo, timeout_s, verbose
    )
