"""Per-incident write gate for the Tier 1 loop (ADD-07 rules 2, 3, 4 and 5).

States:
  investigating    -> a write is allowed (unless wrap-up is due)
  awaiting_verify  -> a write was applied; more writes are refused until verify returns
  resolved         -> verify passed; every write is refused, reads stay allowed

Tools named in neither `write_tools` nor `read_tools` are treated as writes (fail closed).
Every refusal is logged through `GateLog` (rule 7).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from agent.stop_rules.gatelog import GateLog
from agent.stop_rules.reasons import Reason

VERIFY_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "verify.schema.json"

SignatureCheck = Callable[[Mapping[str, Any]], bool]
WallClock = Callable[[], datetime]
# A verify must start after the write it checks. Allow for sub-second clock jitter only.
VERIFY_CLOCK_SKEW = timedelta(seconds=1)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@cache
def _verify_validator() -> Draft202012Validator:
    schema = json.loads(VERIFY_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def verify_passed(
    result: Mapping[str, Any],
    incident_id: str,
    signature_ok: SignatureCheck | None = None,
    not_before: datetime | None = None,
) -> bool:
    """True only for a schema-valid, passing verify result for this incident.

    - `started` must not be earlier than `not_before` (the write it verifies), so a stale
      verify.json from an earlier cycle or run can't count.
    - `durable` (ADD-02) must be true once the field is present.
    - `signature_ok` (ADD-06) can veto; until signing lands, unsigned results count.
    Anything malformed counts as not passed: `fixed` must never come from bad data.
    """
    if not isinstance(result, Mapping):
        return False
    if result.get("incident_id") != incident_id or result.get("pass") is not True:
        return False
    if "durable" in result and result["durable"] is not True:
        return False
    if any(True for _ in _verify_validator().iter_errors(dict(result))):
        return False
    if not_before is not None:
        started = _started(result)
        if started is None or started < not_before - VERIFY_CLOCK_SKEW:
            return False
    return signature_ok is None or bool(signature_ok(result))


def _started(result: Mapping[str, Any]) -> datetime | None:
    """`started` as an aware datetime; None if it can't be parsed (caller fails closed)."""
    try:
        # RFC 3339 allows lowercase "t"/"z"; fromisoformat does not.
        started = datetime.fromisoformat(str(result["started"]).upper())
    except (KeyError, ValueError):
        return None
    return started if started.tzinfo else started.replace(tzinfo=UTC)


@dataclass(frozen=True)
class VerifyRecord:
    """One verify result as the loop saw it. `evidence_id` is its run-log line."""

    result: Mapping[str, Any]
    evidence_id: str
    captured_at: float
    passed: bool

    @classmethod
    def from_result(
        cls,
        result: Mapping[str, Any],
        incident_id: str,
        *,
        evidence_id: str,
        captured_at: float | None = None,
        signature_ok: SignatureCheck | None = None,
        not_before: datetime | None = None,
    ) -> VerifyRecord:
        return cls(
            result=result,
            evidence_id=evidence_id,
            captured_at=time.monotonic() if captured_at is None else captured_at,
            passed=verify_passed(result, incident_id, signature_ok, not_before),
        )


class GateState(StrEnum):
    INVESTIGATING = "investigating"
    AWAITING_VERIFY = "awaiting_verify"
    RESOLVED = "resolved"


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: Reason | None = None

    def as_tool_result(self) -> dict[str, str]:
        """What the model sees in place of the tool's output when refused."""
        if self.allowed or self.reason is None:
            raise ValueError("only refusals have a tool result")
        return {"refused": self.reason.value}


ALLOWED = GateDecision(allowed=True)


class StopRuleGate:
    def __init__(
        self,
        incident_id: str,
        *,
        write_tools: frozenset[str],
        read_tools: frozenset[str],
        log: GateLog,
        wall_now: WallClock = _utc_now,
    ) -> None:
        overlap = write_tools & read_tools
        if overlap:
            raise ValueError(f"tools listed as both read and write: {sorted(overlap)}")
        self.incident_id = incident_id
        self.write_tools = write_tools
        self.read_tools = read_tools
        self.log = log
        self._state = GateState.INVESTIGATING
        self._writes_applied = 0
        self._last_verify: VerifyRecord | None = None
        self._last_write_at: datetime | None = None
        self._wall_now = wall_now

    @property
    def state(self) -> GateState:
        return self._state

    @property
    def writes_applied(self) -> int:
        return self._writes_applied

    @property
    def last_verify(self) -> VerifyRecord | None:
        return self._last_verify

    @property
    def last_write_at(self) -> datetime | None:
        """Wall-clock time of the latest write; a verify must start after it."""
        return self._last_write_at

    def is_write(self, tool: str) -> bool:
        return tool not in self.read_tools

    def check(self, tool: str, args: Any, *, wrap_up: bool = False) -> GateDecision:
        """Decide whether `tool` may run now. Refusals are logged."""
        if not self.is_write(tool):
            return ALLOWED
        reason = self._write_refusal(wrap_up)
        if reason is None:
            return ALLOWED
        self.log.refusal(reason, tool=tool, args=args, summary=f"refused write: {reason.value}")
        return GateDecision(allowed=False, reason=reason)

    def _write_refusal(self, wrap_up: bool) -> Reason | None:
        if self._state is GateState.RESOLVED:
            return Reason.INCIDENT_RESOLVED
        if self._state is GateState.AWAITING_VERIFY:
            return Reason.ONE_CHANGE_PER_VERIFY_CYCLE
        if wrap_up:
            return Reason.WRAP_UP_NO_NEW_CHANGE
        return None

    def record_write(self) -> None:
        """Call after an allowed write ran. Starts the verify cycle."""
        if self._state is not GateState.INVESTIGATING:
            raise RuntimeError(f"write recorded in state {self._state}; check() must allow it")
        self._writes_applied += 1
        self._last_write_at = self._wall_now()
        self._state = GateState.AWAITING_VERIFY

    def record_verify(self, record: VerifyRecord) -> None:
        """Call with every verify result. Pass -> resolved; fail -> a new cycle may start."""
        self._last_verify = record
        self._state = GateState.RESOLVED if record.passed else GateState.INVESTIGATING
