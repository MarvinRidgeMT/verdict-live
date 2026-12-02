"""Fixtures for the ADD-04 admission policy tests.

Helper code lives in policyhelpers.py next to this file; pytest runs with
--import-mode=importlib, so this directory is put on sys.path for it.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import policyhelpers as ph  # noqa: E402


@pytest.fixture
def scratch(locked_cluster: None) -> Iterator[ph.Scratch]:
    """Scratch objects, created under the cluster lock and deleted after the test."""
    with ph.scratch() as s:
        yield s
