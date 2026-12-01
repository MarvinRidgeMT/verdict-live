"""The clock every Tier 1 turn sees (ADD-07 rule 5).

Incident-Arena suggests giving agents a clock; more reasoning effort alone barely helped.
Each turn's prompt starts with `render_turn_header(...)`: elapsed time, budget, turns used,
the gate state and the last verify status with its age. At 80% of either budget the header
tells the model to wrap up, and the gate refuses new changes (Reason.WRAP_UP_NO_NEW_CHANGE).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from agent.stop_rules.gate import VerifyRecord

WRAP_UP_FRACTION = 0.8


@dataclass(frozen=True)
class ClockSnapshot:
    elapsed_s: float
    budget_s: float
    turns_used: int
    turn_budget: int
    last_verify_status: str  # "none" | "pass" | "fail"
    last_verify_age_s: float | None
    wrap_up: bool
    exhausted: bool  # time or turns used up: no new turn may start
    time_exhausted: bool  # time used up: stop running tool calls mid-turn too


class Clock:
    def __init__(
        self, budget_s: float, turn_budget: int, now: Callable[[], float] = time.monotonic
    ) -> None:
        if budget_s <= 0 or turn_budget <= 0:
            raise ValueError("budget_s and turn_budget must be positive")
        self.budget_s = budget_s
        self.turn_budget = turn_budget
        self.now = now
        self.started = now()
        self.turns_used = 0

    def tick_turn(self) -> None:
        self.turns_used += 1

    def snapshot(self, last_verify: VerifyRecord | None) -> ClockSnapshot:
        t = self.now()
        elapsed = t - self.started
        time_frac = elapsed / self.budget_s
        turn_frac = self.turns_used / self.turn_budget
        used = max(time_frac, turn_frac)
        if last_verify is None:
            status, age = "none", None
        else:
            status = "pass" if last_verify.passed else "fail"
            age = max(0.0, t - last_verify.captured_at)
        return ClockSnapshot(
            elapsed_s=elapsed,
            budget_s=self.budget_s,
            turns_used=self.turns_used,
            turn_budget=self.turn_budget,
            last_verify_status=status,
            last_verify_age_s=age,
            wrap_up=used >= WRAP_UP_FRACTION,
            exhausted=used >= 1.0,
            time_exhausted=time_frac >= 1.0,
        )


WRAP_UP_TEXT = (
    "WRAP UP: you are past 80% of your budget. Do not start a new change (write tools are "
    "refused). Declare now: your current cause set, and decision ask_human unless verify "
    "has already passed."
)


def render_turn_header(snap: ClockSnapshot, gate_state: str) -> str:
    """One block at the top of every turn's prompt. Field names are stable for tests/eval."""
    age = "n/a" if snap.last_verify_age_s is None else f"{snap.last_verify_age_s:.0f}"
    lines = [
        "[clock]",
        f"elapsed_s={snap.elapsed_s:.0f} budget_s={snap.budget_s:.0f} "
        f"turns_used={snap.turns_used}/{snap.turn_budget}",
        f"gate={gate_state} last_verify={snap.last_verify_status} age_s={age}",
    ]
    if snap.wrap_up:
        lines.append(WRAP_UP_TEXT)
    return "\n".join(lines)
