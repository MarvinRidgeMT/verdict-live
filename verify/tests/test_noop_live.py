"""Live no-op proof: inject one train variant per family, fix nothing, run its contract.

With the default window (120 s) and timeout (600 s), a no-op must fail every family's
contract, except `benign_noise`, where doing nothing is the right answer and the contract
must pass. Needs kind-verdict, `make kubeconfigs`, and P2's `faults` package; about 12
minutes per family, so run it on its own:

    RUN_LIVE=1 uv run pytest verify/tests/test_noop_live.py -v

One JSON line per family is appended to `runs/noop-live.jsonl`.

Each family holds the cluster lock from snapshot to clear (`locked_cluster`), so no other
session's `make sync` or test can change the cluster in the middle of a measurement; the
injector re-enters the same lock. Seen live: another session's sync put a ConfigMap fault
back to healthy halfway through a run.
"""

from __future__ import annotations

import json
import signal
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from verify import config

pytestmark = pytest.mark.live
faults = pytest.importorskip("faults", reason="P2's faults package is not on this branch")

# One train variant per family (train ids and ground truth are public; held-out never here).
VARIANTS = {
    "oom": "oom-cart-fast",
    "crashloop_env": "env-frontend-checkout-addr",
    "bad_probe": "probe-cart-ready-port",
    "stuck_rollout": "rollout-payment-tag",
    "netpol_cascade": "netpol-currency-checkout-only",
    "latency": "lat-catalog-delay",
    "configmap_typo": "cm-cart-port",
    "wrong_selector": "sel-catalog-canary",
    "benign_noise": "benign-ads-cpu-a",
    "two_faults": "two-cart-oom-catalog-delay",
}
NOOP_SHOULD_PASS = frozenset({"benign_noise"})


HEALTH_WAIT_S = 300


def _clear_if_started(run_id: str) -> None:
    """Clear the run if inject got far enough to record it (it may have refused first)."""
    from faults import records

    if records.record_path(run_id).exists():
        faults.clear(run_id)


def _wait_until_green() -> None:
    """Under the lock, give the cluster a few minutes to finish settling from whoever held
    the lock before (seen live: a family refused because a pod was still restarting)."""
    deadline = time.monotonic() + HEALTH_WAIT_S
    while True:
        status = subprocess.run(
            ["make", "-C", str(config.REPO_ROOT), "status"], capture_output=True, check=False
        )
        if status.returncode == 0:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"cluster not green after {HEALTH_WAIT_S}s; not injecting")
        time.sleep(15)


# Waiting sessions poll the lock every second; without a gap the next family would take it
# again at once and starve them for the whole suite (seen live: five runs queued).
LOCK_YIELD_S = 30


@pytest.fixture
def lock_yield() -> None:
    """Before each family, leave the cluster lock free long enough for others to go."""
    time.sleep(LOCK_YIELD_S)


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


@pytest.fixture
def sigterm_clears_the_fault() -> Iterator[None]:
    """Stopping the suite (SIGTERM) runs the test's cleanup: the fault is cleared while the
    lock is still held, instead of being left on the cluster for the next lock holder."""
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.mark.parametrize("family", sorted(VARIANTS))
def test_noop_after_injection(
    family: str, lock_yield: None, sigterm_clears_the_fault: None, locked_cluster: None
) -> None:
    from verdict_common.ids import new_id
    from verify import run, write_snapshot

    incident_id = new_id("inc")
    contract = family  # contract ids are the family names (verify/contracts.yaml)
    line: dict = {"family": family, "contract": contract, "incident_id": incident_id}
    try:
        _wait_until_green()
        write_snapshot(config.run_dir(incident_id) / "snapshot.json")
        # Our own run id, so a half-finished inject (Ctrl-C / SIGTERM mid-inject, seen
        # live) is still cleared: faults.clear handles any state, including "injecting".
        run_id = new_id("run")
        try:
            faults.inject(VARIANTS[family], run_id=run_id)
            gt = faults.resolved_ground_truth(run_id)
            targets = tuple(c.resource for c in gt.root_causes if "/" in c.resource)
            result = run(contract, incident_id, targets)
        finally:
            _clear_if_started(run_id)
        line |= {
            "pass": result.passed,
            "failed_checks": result.failed_checks,
            "reason": result.reason,
        }
    except BaseException as exc:  # incl. KeyboardInterrupt from SIGTERM: still recorded
        line["error"] = f"{type(exc).__name__}: {exc}"[:2000]
        raise
    finally:
        line["at"] = datetime.now(UTC).isoformat(timespec="seconds")
        with (config.runs_dir() / "noop-live.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    if family in NOOP_SHOULD_PASS:
        assert result.passed, f"{family}: doing nothing should pass: {result.reason}"
    else:
        assert not result.passed, f"{family}: a no-op passed its contract"
