"""The boundary between P6 and the work it depends on.

Everything P6 needs from the cluster, the fault suite, verify and the incident
builder goes through ``Platform``. ``ClusterPlatform`` already uses the shared
P0 helpers (``verdict_common``: opaque ids, the cluster lock, the run log). The
rest raise ``NotWiredError`` naming the piece that is missing; wiring P6 up
means filling those methods in by calling P1-P4. Nothing else in the history
package should need to change.

Wiring note: ``cluster_lock()`` is an flock on a fresh file descriptor, so it is
not re-entrant within one process. The runner already holds it around each
sample, so the methods below must call P1-P4 functions that do NOT take the
lock themselves (or the run deadlocks until the 30-minute lock timeout).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Protocol

from verdict_common.cluster import assert_kind_context, cluster_lock
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog

from .models import Alert, Evidence, TimingEstimate, Variant, Window

RUNS_DIR = Path("runs")


class Platform(Protocol):
    # --- P2: fault catalog -------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        """Train-split variants only. Must not open any held-out file."""
        ...

    def timing_estimate(self) -> TimingEstimate:
        """Typical reset and clear durations, from P2's recorded runs."""
        ...

    # --- P0: shared helpers ----------------------------------------------------
    def new_id(self, prefix: str) -> str: ...

    def cluster_lock(self) -> AbstractContextManager[None]: ...

    def run_log(self, **fields: Any) -> None:
        """Append one run-log line (contracts/runlog.schema.json)."""
        ...

    # --- P1: cluster ------------------------------------------------------
    def reset(self) -> None: ...

    def set_load(self, users_factor: float) -> bool:
        """Scale USERS on the load generator. Return False (and change nothing)
        if that would need a restart."""
        ...

    # --- P2: faults -------------------------------------------------------
    def inject(self, variant: Variant, onset_delay_s: float) -> None: ...

    def clear(self, variant: Variant | None) -> None: ...

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None: ...

    # --- P3: verify -------------------------------------------------------
    def verify(self, contract: str) -> bool: ...

    # --- P4: incident builder ----------------------------------------------
    def build_incident(self, window: Window) -> Mapping[str, Any]:
        """A contracts/incident.schema.json incident for the window. The schema needs
        at least one alert, so a window with no alert (healthy, quiet benign noise)
        must carry the always-firing Watchdog alert (severity "none")."""
        ...

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence: ...

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        """P4's leak check over one sample folder; empty when clean."""
        ...


class NotWiredError(NotImplementedError):
    """A Platform method whose backing work (P1-P4) is not merged yet."""


def _missing(what: str, owner: str) -> NotWiredError:
    return NotWiredError(
        f"{what} needs {owner}, which is not merged yet. "
        "Wire it in eval/verdict_eval/history/platform.py, or use --simulate."
    )


class ClusterPlatform:
    """The real platform. P0 helpers are wired; P1-P4 parts raise until they merge."""

    def __init__(self, runs_dir: Path = RUNS_DIR) -> None:
        self.runs_dir = runs_dir

    # --- P0 (wired) --------------------------------------------------------------
    def new_id(self, prefix: str) -> str:
        return new_id(prefix)

    @contextmanager
    def cluster_lock(self) -> Iterator[None]:
        with cluster_lock("verdict_eval.history sample"):
            assert_kind_context()  # re-checked once the lock is held
            yield

    def run_log(self, **fields: Any) -> None:
        append_runlog(self.runs_dir / f"{fields['run_id']}.jsonl", **fields)

    # --- not wired yet -----------------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        raise _missing("loading train variants", "P2 (fault suite)")

    def timing_estimate(self) -> TimingEstimate:
        raise _missing("reset/clear timings", "P2 (fault suite)")

    def reset(self) -> None:
        raise _missing("reset", "P1 (cluster)")

    def set_load(self, users_factor: float) -> bool:
        raise _missing("load generator control", "P1 (cluster)")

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

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        raise _missing("leak check", "P4 (incident builder)")


def get_platform(simulate: bool = False) -> Platform:
    if simulate:
        from .simulated import SimulatedPlatform

        return SimulatedPlatform()
    return ClusterPlatform()
