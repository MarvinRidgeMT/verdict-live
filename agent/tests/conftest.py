"""Shared fixtures for agent tests: config, a run logger in tmp_path."""

from __future__ import annotations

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
