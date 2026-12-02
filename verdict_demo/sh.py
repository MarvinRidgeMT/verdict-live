"""Small subprocess helpers that never raise for a missing binary or a timeout."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

NOT_FOUND = 127
TIMED_OUT = 124


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.code == 0


def run(
    cmd: Sequence[str],
    timeout: float = 30,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> Result:
    """Run a command and capture its output (no shell)."""
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=dict(env) if env is not None else None,
            cwd=cwd,
        )
    except FileNotFoundError:
        return Result(NOT_FOUND, "", f"{cmd[0]}: command not found")
    except subprocess.TimeoutExpired:
        return Result(TIMED_OUT, "", f"{' '.join(cmd)}: timed out after {timeout:.0f}s")
    return Result(proc.returncode, proc.stdout, proc.stderr)
