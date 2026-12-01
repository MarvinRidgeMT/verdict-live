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


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    return make_run_dir(tmp_path)


@pytest.fixture
def human_run_dir(tmp_path: Path) -> Path:
    return make_run_dir(tmp_path, human=True)
