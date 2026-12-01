"""Test data shared by the stop-rule tests (imported, not a fixture module)."""

from __future__ import annotations

from typing import Any

RUN_ID = "run-0123456789ab"
INCIDENT_ID = "inc-0123456789ab"
OTHER_INCIDENT_ID = "inc-fedcba987654"


def make_verify(passed: bool, incident_id: str = INCIDENT_ID, **extra: Any) -> dict[str, Any]:
    """A verify.json that validates against contracts/verify.schema.json."""
    return {
        "schema_version": "0.1",
        "incident_id": incident_id,
        "contract": "pod_stable_and_slo",
        "pass": passed,
        "started": "2026-12-03T14:12:05.210Z",
        "ended": "2026-12-03T14:17:05.884Z",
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
