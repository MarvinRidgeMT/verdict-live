"""The boundary between P6 and the work it depends on (P1-P4).

Everything P6 needs from the cluster, the fault suite, verify and the incident
builder goes through ``Platform``. Until P1-P4 land, ``UnwiredPlatform`` stands in
and says which piece is missing. Wiring P6 up means writing one class that
implements this protocol by calling the real modules; nothing else in the
history package should need to change.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from .models import Alert, Evidence, TimingEstimate, Variant, Window


class Platform(Protocol):
    # --- P2: fault catalog -------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        """Train-split variants only. Must not open any held-out file."""

    def timing_estimate(self) -> TimingEstimate:
        """Typical reset and clear durations, from P2's recorded runs."""

    # --- P1: cluster ------------------------------------------------------
    def new_id(self, prefix: str) -> str: ...

    def cluster_lock(self) -> AbstractContextManager[None]: ...

    def reset(self) -> None: ...

    def set_load(self, users_factor: float) -> bool:
        """Scale USERS on the load generator. Return False (and change nothing)
        if that would need a restart."""

    def run_log(self, **fields: Any) -> None: ...

    # --- P2: faults -------------------------------------------------------
    def inject(self, variant: Variant, onset_delay_s: float) -> None: ...

    def clear(self, variant: Variant | None) -> None: ...

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None: ...

    # --- P3: verify -------------------------------------------------------
    def verify(self, contract: str) -> bool: ...

    # --- P4: incident builder ----------------------------------------------
    def build_incident(self, window: Window) -> Mapping[str, Any]: ...

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence: ...

    def validate_incident(self, incident: Mapping[str, Any]) -> Sequence[str]:
        """Schema errors; empty when valid."""

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        """P4's leak check over one sample folder; empty when clean."""


class NotWiredError(NotImplementedError):
    """A Platform method whose backing work (P1-P4) is not merged yet."""


def _missing(what: str, owner: str) -> NotWiredError:
    return NotWiredError(
        f"{what} needs {owner}, which is not merged yet. "
        "Wire it in verdict_eval/history/platform.py, or use --simulate."
    )


class UnwiredPlatform:
    """Placeholder until P1-P4 merge. Every cluster-facing call raises."""

    def load_train_variants(self) -> Sequence[Variant]:
        raise _missing("loading train variants", "P2 (fault suite)")

    def timing_estimate(self) -> TimingEstimate:
        raise _missing("reset/clear timings", "P2 (fault suite)")

    def new_id(self, prefix: str) -> str:
        raise _missing("new_id", "P1 (cluster)")

    def cluster_lock(self) -> AbstractContextManager[None]:
        raise _missing("cluster_lock", "P1 (cluster)")

    def reset(self) -> None:
        raise _missing("reset", "P1 (cluster)")

    def set_load(self, users_factor: float) -> bool:
        raise _missing("load generator control", "P1 (cluster)")

    def run_log(self, **fields: Any) -> None:
        raise _missing("run log", "P1 (cluster)")

    def inject(self, variant: Variant, onset_delay_s: float) -> None:
        raise _missing("inject", "P2 (fault suite)")

    def clear(self, variant: Variant | None) -> None:
        raise _missing("clear", "P2 (fault suite)")

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None:
        raise _missing("waiting for alerts", "P2 (fault suite)")

    def verify(self, contract: str) -> bool:
        raise _missing("verify run", "P3 (verify)")

    def build_incident(self, window: Window) -> Mapping[str, Any]:
        raise _missing("build_incident", "P4 (incident builder)")

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence:
        raise _missing("evidence collection", "P4 (incident builder)")

    def validate_incident(self, incident: Mapping[str, Any]) -> Sequence[str]:
        raise _missing("incident schema validation", "P4 (incident builder)")

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        raise _missing("leak check", "P4 (incident builder)")


def get_platform(simulate: bool = False) -> Platform:
    if simulate:
        from .simulated import SimulatedPlatform

        return SimulatedPlatform()
    return UnwiredPlatform()
