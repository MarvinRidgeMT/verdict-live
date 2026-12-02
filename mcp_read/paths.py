"""Repository paths used by mcp_read and incident (overridable for tests)."""

import os
from pathlib import Path

REPO_ROOT = Path(os.environ.get("VERDICT_REPO_ROOT", Path(__file__).resolve().parents[1]))
CONTRACTS_DIR = Path(__file__).resolve().parents[1] / "contracts"


def runs_dir() -> Path:
    """Where run folders live (``runs/``; ``VERDICT_RUNS_DIR`` overrides, e.g. in tests)."""
    return Path(os.environ.get("VERDICT_RUNS_DIR", REPO_ROOT / "runs"))
