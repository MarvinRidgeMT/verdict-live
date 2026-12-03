"""Shared fixtures: a copy of the example run folder, with or without human input."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def make_run_dir(dest: Path, *, human: bool = False, source: str = "example") -> Path:
    run_dir = dest / "inc-3f9a1c0b7e2d"
    shutil.copytree(FIXTURES / source, run_dir)
    if human:
        shutil.copy(FIXTURES / "human" / "human_evidence.json", run_dir / "human_evidence.json")
        extra = (FIXTURES / "human" / "runlog.jsonl").read_text(encoding="utf-8")
        with (run_dir / "runlog.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(extra)
    return run_dir


@pytest.fixture(autouse=True)
def runs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test's run folders live under its own temp dir, which is the runs root."""
    from postmortem import load

    monkeypatch.setattr(load, "RUNS_ROOT", tmp_path)
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path))  # the runs dir memory accepts
    monkeypatch.delenv("VERDICT_RUN_ID", raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def real_memory_resolve(monkeypatch: pytest.MonkeyPatch):
    """Pin the memory API to "not installed" so no test writes the real incident store.

    Returns the real resolver for the one test that checks it; a test that wants the API
    "installed" injects its own with monkeypatch.setattr(memory, "_resolve", ...).
    """
    from postmortem import memory

    real = memory._resolve
    monkeypatch.setattr(memory, "_resolve", lambda: None)
    return real


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    return make_run_dir(tmp_path)


@pytest.fixture
def human_run_dir(tmp_path: Path) -> Path:
    return make_run_dir(tmp_path, human=True)
