"""The Tier 1 clock: ADD-07's Clock plus list-price spend, rendered into every prompt.

Example line (spec Part D):
[clock] elapsed 212s / 420s · turns 7/12 · list-price $0.41 / $1.50 · last verify: none ·
at 80% of budget, return your cause set and ask_human

Wrap-up starts at 80% of time, turns *or* list-price; the gate refuses new changes from then on.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent.stop_rules.clock import WRAP_UP_FRACTION, Clock
from agent.stop_rules.gate import VerifyRecord
from agent.tier1.settings import Tier1Settings

STANDING = "at 80% of budget, return your cause set and ask_human"
WRAP_UP = "WRAP UP NOW: no more investigation; return your current answer"


class Tier1Clock:
    def __init__(
        self,
        settings: Tier1Settings,
        now: Callable[[], float] = time.monotonic,
        turn_budget: int | None = None,
    ) -> None:
        turns = turn_budget or (
            settings.max_turns_investigate + settings.max_turns_skeptic + settings.max_turns_fix
        )
        self._clock = Clock(settings.budget_s, turns, now=now)
        self.budget_usd = settings.budget_usd
        self.spent_usd = 0.0
        self.tokens = 0

    @property
    def turns_used(self) -> int:
        return self._clock.turns_used

    def tick_turns(self, n: int) -> None:
        for _ in range(max(0, n)):
            self._clock.tick_turn()

    def spend(self, usd: float, tokens: int = 0) -> None:
        self.spent_usd = round(self.spent_usd + max(0.0, usd), 6)
        self.tokens += max(0, int(tokens))

    def _snap(self, last_verify: VerifyRecord | None = None):
        return self._clock.snapshot(last_verify)

    @property
    def wrap_up(self) -> bool:
        # Time and list-price only: each claude -p call already has its own --max-turns cap,
        # and counting turns across calls wrapped up a normal run before its fix (live gate,
        # 2026-12-02: 15% of the time and money used). Turns stay in the clock line.
        return bool(self.wrap_up_reason())

    def wrap_up_reason(self) -> str:
        snap = self._snap()
        if snap.elapsed_s >= WRAP_UP_FRACTION * snap.budget_s:
            return f"time {snap.elapsed_s:.0f}s of {snap.budget_s:.0f}s"
        if self.spent_usd >= round(WRAP_UP_FRACTION * self.budget_usd, 6):
            return f"list-price ${self.spent_usd:.2f} of ${self.budget_usd:.2f}"
        return ""

    @property
    def exhausted(self) -> bool:
        snap = self._snap()
        return snap.elapsed_s >= snap.budget_s or self.spent_usd >= self.budget_usd

    @property
    def remaining_s(self) -> float:
        snap = self._snap()
        return max(0.0, snap.budget_s - snap.elapsed_s)

    @property
    def remaining_usd(self) -> float:
        return max(0.0, round(self.budget_usd - self.spent_usd, 6))

    def line(self, last_verify: VerifyRecord | None) -> str:
        s = self._snap(last_verify)
        verify = "none"
        if s.last_verify_status != "none":
            verify = f"{s.last_verify_status} {s.last_verify_age_s:.0f}s ago"
        parts = [
            f"[clock] elapsed {s.elapsed_s:.0f}s / {s.budget_s:.0f}s",
            f"turns {s.turns_used}/{s.turn_budget}",
            f"list-price ${self.spent_usd:.2f} / ${self.budget_usd:.2f}",
            f"last verify: {verify}",
            STANDING,
        ]
        if self.wrap_up:
            parts.append(WRAP_UP)
        return " · ".join(parts)
