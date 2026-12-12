"""Test data shared by the stop-rule tests (imported, not a fixture module)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

RUN_ID = "run-0123456789ab"
INCIDENT_ID = "inc-0123456789ab"
OTHER_INCIDENT_ID = "inc-fedcba987654"


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def make_verify(passed: bool, incident_id: str = INCIDENT_ID, **extra: Any) -> dict[str, Any]:
    """A verify.json that validates against contracts/verify.schema.json, run just now."""
    now = datetime.now(UTC)
    return {
        "schema_version": "2.0",
        "incident_id": incident_id,
        "run_id": "run-0123456789ab",
        "fix_commit": "9d0e7c1a5b3f2e4d6c8a0b1f3e5d7c9a1b2c3d4e",
        "contract": "pod_stable_and_slo",
        "pass": passed,
        "started": iso(now),
        "ended": iso(now + timedelta(seconds=1)),
        "checks": [
            {
                "name": "rollout_complete",
                "pass": passed,
                "observed": "1/1 ready" if passed else "0/1 ready",
                "threshold": "all replicas ready",
                "detail": "opaque detail",
            }
        ],
        **extra,
    }
