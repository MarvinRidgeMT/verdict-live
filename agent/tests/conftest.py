"""Shared fixtures for agent tests: config, a run logger in tmp_path."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from agent.config import load_config
from agent.runlog import RunLogger

RUN_ID = "run-0123456789ab"
INCIDENT_ID = "inc-3f9a1c0b7e2d"


@pytest.fixture
def cfg(tmp_path: Path) -> dict:
    cfg = load_config()
    # Never let a unit test read the live cluster (Tier 1's telemetry and verdict-read).
    return {**cfg, "paths": {**cfg["paths"], "reader_kubeconfig": str(tmp_path / "no-reader")}}


@pytest.fixture
def run_log(tmp_path: Path) -> RunLogger:
    return RunLogger(tmp_path / "runlog.jsonl", RUN_ID, INCIDENT_ID)


GATE_DOUBLES = Path(__file__).parent / "fixtures" / "gate_doubles"


@pytest.fixture(autouse=True)
def gate_doubles(monkeypatch: pytest.MonkeyPatch) -> None:
    """S3's gate calls SIE (ADD-13 guard, Qwen3Guard advisory) and kubectl (server dry run).
    Pipeline tests use doubles for both, in-process and in the `python -m agent` subprocess."""
    monkeypatch.setenv("PATH", f"{GATE_DOUBLES / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(filter(None, [str(GATE_DOUBLES), os.environ.get("PYTHONPATH")])),
    )
    monkeypatch.syspath_prepend(str(GATE_DOUBLES))
    # The Qwen3Guard advisory would call SIE for real when a key is in .env: never in tests.
    monkeypatch.setenv("VERDICT_GUARD_ADVISORY", "0")
    for name in [m for m in sys.modules if m == "guard" or m.startswith("guard.")]:
        monkeypatch.delitem(sys.modules, name)


@pytest.fixture(autouse=True)
def verify_key(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway ADD-06 platform key (never .secrets/verify.key) for signed receipts."""
    from verdict_common.signing import generate_key

    key = tmp_path_factory.mktemp("key", numbered=True) / "verify.key"
    generate_key(key)
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(key))
    return key
