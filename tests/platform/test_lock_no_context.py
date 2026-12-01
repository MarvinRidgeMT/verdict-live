"""with_lock_no_context (scripts/lib.sh): cluster create/delete need the lock before
the kind-verdict context exists."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _run(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "KUBECONFIG": str(tmp_path / "missing-kubeconfig"),  # no kind-verdict context
        "VERDICT_CLUSTER_LOCK": str(tmp_path / "cluster.lock"),
    }
    env.pop("VERDICT_CLUSTER_LOCK_HELD", None)
    script = f'source "{ROOT}/scripts/lib.sh"; with_lock_no_context {command}'
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)


def test_runs_without_kind_context_and_passes_exit_code(tmp_path: Path) -> None:
    result = _run(tmp_path, "sh -c 'echo inside; exit 3'")
    assert result.returncode == 3, result.stderr
    assert "inside" in result.stdout


def test_marks_lock_as_held_for_nested_calls(tmp_path: Path) -> None:
    result = _run(tmp_path, "sh -c 'echo held=$VERDICT_CLUSTER_LOCK_HELD'")
    assert result.returncode == 0, result.stderr
    assert f"held={tmp_path / 'cluster.lock'}" in result.stdout
