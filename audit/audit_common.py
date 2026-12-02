"""Helpers shared by the P9 audit scripts (owner: Anish, P9 audit session)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "scripts" / "with-cluster-lock"
EXIT_USAGE = 64

# A runner takes an argv list and returns (exit code, output). Tests pass fakes.
Runner = Callable[[list[str]], tuple[int, str]]


def default_run(cmd: list[str]) -> tuple[int, str]:
    """Run `cmd` without a shell. Output is stdout on success, stdout + stderr on failure.

    Keeping stderr out on success matters: kubectl prints warnings there, and they must not
    end up parsed as table rows or as the yes/no answer.
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc.filename}"
    if proc.returncode == 0:
        return 0, proc.stdout
    return proc.returncode, proc.stdout + proc.stderr


def inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO)
    except ValueError:
        return False
    return True


def write_evidence_json(path: str | Path, data: Any) -> Path:
    """Write `data` as JSON outside the repo. Evidence may hold ground truth, so never commit it."""
    target = Path(path).expanduser()
    if inside_repo(target):
        print(
            f"refusing to write evidence inside the repo ({target}); the agent may read git "
            "history. Use ~/verdict-audit-evidence/<date>/ instead.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_USAGE)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    return target
