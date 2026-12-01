"""Shared fakes for the human-evidence tests (no network, no SIE key)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest


class FakeSIE:
    """Stands in for ``sie_sdk.SIEClient``: returns canned results and counts calls."""

    def __init__(self, respond: Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any]]):
        self.respond = respond
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def extract(self, model: str, item: dict[str, Any], **kw: Any) -> dict[str, Any]:
        self.calls.append((model, item, kw))
        return copy.deepcopy(self.respond(model, item, kw))


def failing(_model: str, _item: dict[str, Any], _kw: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("boom: upstream 500")


@pytest.fixture
def fake_sie() -> type[FakeSIE]:
    return FakeSIE


@pytest.fixture
def failing_respond() -> Callable[..., dict[str, Any]]:
    return failing
