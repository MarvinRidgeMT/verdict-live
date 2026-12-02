"""Live round-trips.

The whole round-trip holds the cluster lock (`locked_cluster`); faults.inject/clear re-enter it.
That blocks other sessions for up to `timeout_s` per variant, which is the price of an alert
wait nobody else can disturb.

Live round-trips (RUN_LIVE=1, cluster up, `make status` green, run under the cluster lock):
inject → an expected alert fires within timeout → clear → healthy. Records time-to-alert in
faults/.runs/time_to_alert.jsonl for the README table.

Run one variant per family:
    RUN_LIVE=1 uv run pytest faults/tests/test_live.py
"""

from __future__ import annotations

import json
import os
import time
import urllib.request

import pytest

import faults
from faults import paths
from faults.catalog import load_catalog

ALERTMANAGER = os.environ.get("ALERTMANAGER_URL", "http://localhost:9093")
POLL_S = 10

CATALOG = load_catalog(include_heldout=False)
ONE_PER_FAMILY = {v.family: v.id for v in reversed(CATALOG.select("train"))}
LIVE_IDS = os.environ.get("LIVE_VARIANTS", ",".join(sorted(ONE_PER_FAMILY.values()))).split(",")


def _firing() -> dict[str, str]:
    """Active alerts as {fingerprint: alertname}. Compare fingerprints (one per label set), not
    names: an alert of the same name still firing from an earlier run, e.g. PodCrashLooping
    for another pod, must not hide ours."""
    with urllib.request.urlopen(f"{ALERTMANAGER}/api/v2/alerts?active=true", timeout=10) as r:
        return {a["fingerprint"]: a["labels"]["alertname"] for a in json.load(r)}


def _new_alerts(before: dict[str, str]) -> set[str]:
    return {name for fp, name in _firing().items() if fp not in before}


# Benign noise must not look like a real outage (decision D1): no SLO or rollout alert.
NOT_BENIGN = {"HighErrorRate", "HighLatencyP95", "DeploymentRolloutStuck", "PodNotReady"}
BENIGN_WATCH_S = 120  # keep watching after the expected alert, to catch a late SLO alert


LOCK_GAP_S = 30  # other sessions poll the lock every second; give them a real turn


@pytest.fixture
def lock_gap() -> None:
    """Leave the lock free for a while before each variant. `locked_cluster` releases it at the
    end of a test, but the next test would re-take it within milliseconds and starve every
    other session waiting on the cluster."""
    time.sleep(LOCK_GAP_S)


@pytest.mark.live
@pytest.mark.parametrize("variant_id", LIVE_IDS)
def test_round_trip(variant_id, lock_gap, locked_cluster):
    """`locked_cluster` holds the cluster lock for the whole round-trip (inject and clear
    re-enter it), so no other session's change can land while we wait for the alert."""
    v = CATALOG.variant(variant_id)
    before = _firing()
    rec = faults.inject(variant_id)
    t0 = time.monotonic()
    fired, seen = None, set()
    benign = v.family == "benign_noise"
    try:
        while time.monotonic() - t0 < v.timeout_s:
            seen |= _new_alerts(before)
            if fired is None and seen & set(v.expected_alerts):
                fired = time.monotonic() - t0
            if fired is not None and (not benign or time.monotonic() - t0 > fired + BENIGN_WATCH_S):
                break
            time.sleep(POLL_S)
    finally:
        faults.clear(rec.run_id)
    out = paths.RUNS_DIR / "time_to_alert.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a") as fh:
        fh.write(
            json.dumps(
                {
                    "variant": variant_id,
                    "seconds": fired,
                    "alerts": sorted(seen),
                    "onset_delay_s": rec.onset_delay_s,
                    "params": [c.params for c in v.components],
                }
            )
            + "\n"
        )
    assert fired is not None, (
        f"none of {v.expected_alerts} fired within {v.timeout_s}s (saw {sorted(seen)})"
    )
    if benign:
        assert not seen & NOT_BENIGN, f"benign variant raised {sorted(seen & NOT_BENIGN)}"
