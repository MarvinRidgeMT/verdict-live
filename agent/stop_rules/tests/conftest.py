"""Shared fixtures for the stop-rule tests (no cluster, no model)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.tests.factories import INCIDENT_ID, RUN_ID


@pytest.fixture
def runlog_path(tmp_path: Path) -> Path:
    return tmp_path / "run.jsonl"


@pytest.fixture
def gate_log(runlog_path: Path) -> GateLog:
    return GateLog(runlog_path, RUN_ID, INCIDENT_ID)


@pytest.fixture
def read_lines(runlog_path: Path) -> Callable[[], list[dict[str, Any]]]:
    def _read() -> list[dict[str, Any]]:
        if not runlog_path.exists():
            return []
        return [json.loads(x) for x in runlog_path.read_text(encoding="utf-8").splitlines()]

    return _read


@pytest.fixture
def refusals(read_lines: Callable[[], list[dict[str, Any]]]) -> Callable[[], list[str]]:
    """Reason codes of every gate refusal logged so far, in order."""

    def _reasons() -> list[str]:
        return [
            line["extra"]["reason"]
            for line in read_lines()
            if line["component"] == "gate" and not line["ok"]
        ]

    return _reasons
