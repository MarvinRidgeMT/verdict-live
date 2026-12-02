from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from verdict_eval.history.guard import select_train_variants
from verdict_eval.history.plan import Plan, build_plan
from verdict_eval.history.runner import RunContext
from verdict_eval.history.simulated import SimulatedPlatform
from verdict_eval.history.store import HistoryStore


@pytest.fixture
def sim() -> SimulatedPlatform:
    return SimulatedPlatform()


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    return HistoryStore(tmp_path / "history")


def _make_plan(platform: SimulatedPlatform, budget_h: float = 1.0, seed: int = 7) -> Plan:
    variants = select_train_variants(platform.load_train_variants)
    return build_plan(variants, platform.timing_estimate(), budget_h, seed, platform.new_id, "hist")


@pytest.fixture
def make_plan() -> Callable[..., Plan]:
    return _make_plan


@pytest.fixture
def make_ctx(store: HistoryStore) -> Callable[..., RunContext]:
    def _make(platform: SimulatedPlatform, plan: Plan | None = None) -> RunContext:
        plan = plan or _make_plan(platform)
        store.write_plan(plan)
        variants = {v.variant_id: v for v in platform.load_train_variants()}
        return RunContext(
            platform,
            store,
            plan,
            "run-0123456789ab",
            variants,
            platform.clock,
            platform.sleep,
            lambda _msg: None,
        )

    return _make
