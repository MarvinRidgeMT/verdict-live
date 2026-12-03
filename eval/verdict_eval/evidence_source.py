"""Make Verdict's runs use the real evidence pipeline, and catch any run that didn't.

`agent/evidence.py` takes evidence.json from the run dir, else `$VERDICT_EVIDENCE_CMD`, else
(with `evidence.allow_mock: true`, the agent's default) the P11 mock. `make e2e` runs the
evidence step itself, but the eval runner and `tier1_gate` start the agent alone, so until
Dec 2 every one of their runs silently got the mock's 1-3 alert/log facts: no SIE facts, so
Tier 0 could never fire, SIE on and off were the same system, and Tier 1 was calibrated on
evidence the agent never sees in a real incident.

Both now set `$VERDICT_EVIDENCE_CMD` from `systems.verdict.evidence_command` (eval config),
always, so a stray value in the caller's shell can't change what was pre-registered. A run
whose evidence.json still came from the mock is flagged (`mock_evidence`) and never scored.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EVIDENCE_CMD_ENV = "VERDICT_EVIDENCE_CMD"  # read by agent/evidence.py
# Same command as integration/config.yaml steps.evidence.real ({python} = the agent's own
# interpreter; agent/evidence.py fills {incident} and {run_dir}).
DEFAULT_EVIDENCE_COMMAND = "{python} -m evidence --incident {incident} --run-dir {run_dir}"
MOCK_PRODUCER = "sie.mock"  # integration.mocks.evidence COMPONENT


def evidence_command(cfg: dict[str, Any] | None) -> str:
    verdict = ((cfg or {}).get("systems") or {}).get("verdict") or {}
    return str(verdict.get("evidence_command") or DEFAULT_EVIDENCE_COMMAND)


def with_evidence_command(env: dict[str, str], cfg: dict[str, Any] | None) -> dict[str, str]:
    return {**env, EVIDENCE_CMD_ENV: evidence_command(cfg)}


def mock_evidence(run_dir: Path) -> str | None:
    """A reason string if run_dir/evidence.json came from the mock, else None."""
    try:
        doc = json.loads((run_dir / "evidence.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # no evidence at all is the agent's own failure, scored as such
    if isinstance(doc, dict) and doc.get("producer") == MOCK_PRODUCER:
        return f"evidence.json came from the mock ({MOCK_PRODUCER}), not the evidence pipeline"
    return None
