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
from datetime import UTC, datetime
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


def _utc_now() -> datetime:
    return datetime.now(UTC)


@cache
def _verify_validator() -> Draft202012Validator:
    schema = json.loads(VERIFY_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


class VerifyOutcome(StrEnum):
    PASS = "pass"  # trustworthy result, every check passed
    FAIL = "fail"  # trustworthy result, a check failed: a new change may be tried
    INVALID = "invalid"  # untrustworthy result: nothing was verified, writes stay blocked


def classify_verify(
    result: Any,
    incident_id: str,
    signature_ok: SignatureCheck | None = None,
    not_before: datetime | None = None,
) -> VerifyOutcome:
    """Classify one verify result. Only PASS can make a verdict `fixed`.

    INVALID (writes stay blocked; never a new cycle):
    - not a mapping, or fails contracts/verify.schema.json;
    - names another incident;
    - `started` is earlier than `not_before` (the write it should verify), so a stale
      verify.json from an earlier cycle or run can't count. No clock tolerance: verify
      always runs after the write on the same host;
    - `signature_ok` (ADD-06) rejects it or raises. Until signing lands it is None.
    `durable` (ADD-02): `pass: true` with `durable` not true is a FAIL.
    """
    if not isinstance(result, Mapping):
        return VerifyOutcome.INVALID
    if any(True for _ in _verify_validator().iter_errors(dict(result))):
        return VerifyOutcome.INVALID
    if result["incident_id"] != incident_id:
        return VerifyOutcome.INVALID
    if not_before is not None:
        started = _started(result)
        if started is None or started < _to_millis(not_before):
            return VerifyOutcome.INVALID
    if signature_ok is not None:
        try:
            if not signature_ok(result):
                return VerifyOutcome.INVALID
        except Exception:  # noqa: BLE001 - a broken signature check proves nothing
            return VerifyOutcome.INVALID
    if result["pass"] is True and result.get("durable", True) is True:
        return VerifyOutcome.PASS
    return VerifyOutcome.FAIL


def verify_passed(
    result: Any,
    incident_id: str,
    signature_ok: SignatureCheck | None = None,
    not_before: datetime | None = None,
) -> bool:
    return classify_verify(result, incident_id, signature_ok, not_before) is VerifyOutcome.PASS


def _to_millis(t: datetime) -> datetime:
    """Contract timestamps carry milliseconds; compare at that precision, not finer."""
    return t.replace(microsecond=t.microsecond // 1000 * 1000)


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

    result: Any
    evidence_id: str
    captured_at: float
    outcome: VerifyOutcome

    @property
    def passed(self) -> bool:
        return self.outcome is VerifyOutcome.PASS

    @classmethod
    def from_result(
        cls,
        result: Any,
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
            outcome=classify_verify(result, incident_id, signature_ok, not_before),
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
        signature_ok: SignatureCheck | None = None,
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
        self._signature_ok = signature_ok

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

    def classify(self, result: Any) -> VerifyOutcome:
        """What `record_verify(result)` would decide, without changing state."""
        return classify_verify(result, self.incident_id, self._signature_ok, self._last_write_at)

    def record_verify(
        self, result: Any, *, evidence_id: str, captured_at: float | None = None
    ) -> VerifyRecord:
        """Record one raw verify result; the gate classifies it itself (callers can't hand
        it a pre-built outcome). Only acted on while a write awaits verify:

          PASS    -> resolved (terminal: later results are ignored)
          FAIL    -> investigating; one new change may start
          INVALID -> unchanged; nothing was verified, writes stay blocked
        """
        record = VerifyRecord(
            result=result,
            evidence_id=evidence_id,
            captured_at=time.monotonic() if captured_at is None else captured_at,
            outcome=self.classify(result),
        )
        if self._state is not GateState.AWAITING_VERIFY:
            return record
        if record.outcome is VerifyOutcome.INVALID:
            return record
        self._last_verify = record
        self._state = GateState.RESOLVED if record.passed else GateState.INVESTIGATING
        return record
