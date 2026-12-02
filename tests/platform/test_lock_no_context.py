"""with_lock_no_context (scripts/lib.sh): cluster create/delete need the lock before
the kind-verdict context exists."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        **os.environ,
        "KUBECONFIG": str(tmp_path / "missing-kubeconfig"),  # no kind-verdict context
        "VERDICT_CLUSTER_LOCK": str(tmp_path / "cluster.lock"),
        **extra,
    }
    env.pop("VERDICT_CLUSTER_LOCK_HELD", None)
    return env


def _script(command: str) -> str:
    return f'source "{ROOT}/scripts/lib.sh"; with_lock_no_context {command}'


def _run(tmp_path: Path, command: str, **extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", _script(command)],
        env=_env(tmp_path, **extra),
        capture_output=True,
        text=True,
    )


def test_runs_without_kind_context_and_passes_exit_code(tmp_path: Path) -> None:
    result = _run(tmp_path, "sh -c 'echo inside; exit 3'")
    assert result.returncode == 3, result.stderr
    assert "inside" in result.stdout


def test_marks_lock_as_held_for_nested_calls(tmp_path: Path) -> None:
    result = _run(tmp_path, "sh -c 'echo held=$VERDICT_CLUSTER_LOCK_HELD'")
    assert result.returncode == 0, result.stderr
    assert f"held={tmp_path / 'cluster.lock'}" in result.stdout


def test_lock_timeout_exits_75(tmp_path: Path) -> None:
    lock = tmp_path / "cluster.lock"
    holder = subprocess.Popen(
        [
            "python3",
            "-c",
            "import fcntl,os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_CREAT);"
            " fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); time.sleep(30)",
            str(lock),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        result = _run(tmp_path, "true", VERDICT_LOCK_TIMEOUT_S="0.5")
    finally:
        holder.kill()
        holder.wait()
    assert result.returncode == 75, result.stderr
    assert "still held" in result.stderr


def test_invalid_timeout_is_a_usage_error(tmp_path: Path) -> None:
    result = _run(tmp_path, "true", VERDICT_LOCK_TIMEOUT_S="soon")
    assert result.returncode == 64, result.stderr


def test_missing_command_exits_127(tmp_path: Path) -> None:
    result = _run(tmp_path, "/nonexistent/kind")
    assert result.returncode == 127, result.stderr


def test_sigterm_to_lock_holder_reaches_the_command(tmp_path: Path) -> None:
    pidfile, marker = tmp_path / "holder.pid", tmp_path / "got-term"
    child = (
        f'sh -c \'trap "touch {marker}; exit 0" TERM; echo $PPID > {pidfile}; '
        "while :; do sleep 0.1; done'"
    )
    proc = subprocess.Popen(["bash", "-c", _script(child)], env=_env(tmp_path))
    try:
        deadline = time.monotonic() + 10
        while not pidfile.exists() or not pidfile.read_text().strip():
            assert time.monotonic() < deadline, "command never started"
            time.sleep(0.05)
        os.kill(int(pidfile.read_text()), signal.SIGTERM)  # the Python lock holder
        deadline = time.monotonic() + 10
        while not marker.exists():
            assert time.monotonic() < deadline, "SIGTERM was not forwarded to the command"
            time.sleep(0.05)
    finally:
        proc.kill()
        proc.wait()
        subprocess.run(["pkill", "-f", str(pidfile)], check=False)
