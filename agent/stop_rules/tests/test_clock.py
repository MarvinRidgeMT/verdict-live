"""Clock in every turn's prompt (rule 5) and wrap-up at 80% of budget."""

from __future__ import annotations

from agent.stop_rules.clock import Clock, render_turn_header
from agent.stop_rules.gate import VerifyRecord
from agent.stop_rules.tests.factories import INCIDENT_ID, make_verify


class FakeTime:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_snapshot_reports_elapsed_and_turns() -> None:
    now = FakeTime()
    clock = Clock(budget_s=600, turn_budget=20, now=now)
    now.t += 30
    clock.tick_turn()

    snap = clock.snapshot(None)

    assert snap.elapsed_s == 30
    assert snap.turns_used == 1
    assert snap.last_verify_status == "none"
    assert snap.last_verify_age_s is None
    assert not snap.wrap_up
    assert not snap.exhausted


def test_wrap_up_at_80_percent_of_time() -> None:
    now = FakeTime()
    clock = Clock(budget_s=100, turn_budget=20, now=now)
    now.t += 79.9
    assert not clock.snapshot(None).wrap_up
    now.t += 0.1
    assert clock.snapshot(None).wrap_up


def test_wrap_up_at_80_percent_of_turns() -> None:
    clock = Clock(budget_s=600, turn_budget=10, now=FakeTime())
    for _ in range(7):
        clock.tick_turn()
    assert not clock.snapshot(None).wrap_up
    clock.tick_turn()
    assert clock.snapshot(None).wrap_up


def test_exhausted_at_full_budget() -> None:
    now = FakeTime()
    clock = Clock(budget_s=100, turn_budget=3, now=now)
    for _ in range(3):
        clock.tick_turn()
    assert clock.snapshot(None).exhausted

    clock2 = Clock(budget_s=100, turn_budget=30, now=now)
    now.t += 100
    assert clock2.snapshot(None).exhausted


def test_last_verify_status_and_age() -> None:
    now = FakeTime()
    clock = Clock(budget_s=600, turn_budget=20, now=now)
    rec = VerifyRecord.from_result(
        make_verify(False), INCIDENT_ID, evidence_id="ev-00000000000a", captured_at=now.t
    )
    now.t += 12

    snap = clock.snapshot(rec)

    assert snap.last_verify_status == "fail"
    assert snap.last_verify_age_s == 12


def test_header_contains_every_clock_field() -> None:
    now = FakeTime()
    clock = Clock(budget_s=600, turn_budget=20, now=now)
    clock.tick_turn()
    now.t += 42

    header = render_turn_header(clock.snapshot(None), gate_state="investigating")

    for field in ("elapsed_s=42", "budget_s=600", "turns_used=1/20", "last_verify=none"):
        assert field in header
    assert "gate=investigating" in header
    assert "WRAP UP" not in header


def test_header_tells_the_model_to_wrap_up_when_due() -> None:
    now = FakeTime()
    clock = Clock(budget_s=100, turn_budget=20, now=now)
    now.t += 85

    header = render_turn_header(clock.snapshot(None), gate_state="investigating")

    assert "WRAP UP" in header
    assert "ask_human" in header


def test_invalid_budgets_are_rejected() -> None:
    for kwargs in ({"budget_s": 0, "turn_budget": 5}, {"budget_s": 10, "turn_budget": 0}):
        try:
            Clock(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"accepted {kwargs}")
