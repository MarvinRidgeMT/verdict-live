"""Live round-trips.

Unlike other live tests this doesn't use the `locked_cluster` fixture: faults.inject/clear take
the (re-entrant) cluster lock themselves, and holding it across the alert wait would block
other sessions for up to `timeout_s`.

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


def _firing() -> set[str]:
    with urllib.request.urlopen(f"{ALERTMANAGER}/api/v2/alerts?active=true", timeout=10) as r:
        return {a["labels"]["alertname"] for a in json.load(r)}


@pytest.mark.live
@pytest.mark.parametrize("variant_id", LIVE_IDS)
def test_round_trip(variant_id):
    v = CATALOG.variant(variant_id)
    before = _firing()
    rec = faults.inject(variant_id)
    t0 = time.monotonic()
    fired, seen = None, set()
    try:
        while time.monotonic() - t0 < v.timeout_s:
            seen = _firing() - before
            hit = seen & set(v.expected_alerts)
            if hit:
                fired = time.monotonic() - t0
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
                }
            )
            + "\n"
        )
    assert fired is not None, (
        f"none of {v.expected_alerts} fired within {v.timeout_s}s (saw {seen})"
    )
