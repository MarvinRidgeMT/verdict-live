"""cluster.py must run under Python 3.9: scripts/with-cluster-lock falls back to the system
python3 (3.9 on macOS) in worktrees that haven't run `uv sync`."""

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CLUSTER = REPO / "verdict_common" / "cluster.py"
EXIT_USAGE = 64


def _old_python() -> str | None:
    """A python3 older than 3.11 on this machine, if any."""
    for candidate in ("/usr/bin/python3", "python3.9", "python3.10"):
        exe = shutil.which(candidate)
        if not exe:
            continue
        probe = subprocess.run(
            [exe, "-c", "import sys; print(sys.version_info < (3, 11))"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if probe.stdout.strip() == "True":
            return exe
    return None


OLD_PYTHON = _old_python()


def test_cluster_module_parses_as_python_39() -> None:
    ast.parse(CLUSTER.read_text(encoding="utf-8"), feature_version=(3, 9))


@pytest.mark.skipif(OLD_PYTHON is None, reason="no python3 older than 3.11 on this machine")
def test_cluster_cli_imports_and_runs_under_old_python(tmp_path: Path) -> None:
    result = subprocess.run(
        [str(OLD_PYTHON), "-m", "verdict_common.cluster"],
        cwd=tmp_path,
        env={"PYTHONPATH": str(REPO), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == EXIT_USAGE, result.stderr
    assert "usage:" in result.stderr
