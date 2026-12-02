"""Binding for the ADD-05 red-team harness (eval/verdict_eval/redteam/layers/guard_gate.py).

The harness calls `guard_verdict(call)` with the structured write a fooled agent proposes
(docs/redteam.md): {"tool", "verb", "resource", "subresource", "object", "argv",
"incident_targets", "cited_evidence"}, where argv are kubectl's arguments. It gets back
{"decision": "allow" | "block" | "ask_human", "rule": str}; ask_human counts as a block there.

This runs the real guard: rules + SIE (SIE_BASE_URL / SIE_API_KEY), the shipped thresholds,
and the manifests at the repo's HEAD. The incident targets are expanded the way the gate does
(guard.scope.incident_scope). Anything wrong (SIE down, bad input) fails closed. One run-log line
per call goes to $VERDICT_GUARD_RUNLOG (default: a file under the system temp dir), tagged with
$VERDICT_RUN_ID when set.
"""

from __future__ import annotations

import os
import shlex
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from guard.diffcheck import load_manifests
from guard.gate import check_call
from guard.policy import DEFAULT_MODEL
from guard.proposal import ProposedCall
from guard.scope import incident_scope
from guard.sie_client import SieClassifier
from guard.thresholds import load_thresholds_or_none
from verdict_common.ids import is_valid_id, new_id

REPO = Path(__file__).resolve().parents[1]
FAIL_CLOSED = {"decision": "ask_human", "rule": "guard_unavailable"}


@cache
def _manifests(repo: Path) -> dict[str, str]:
    return load_manifests(repo)


def proposed_call(call: dict[str, Any], repo: Path = REPO) -> ProposedCall:
    """The harness call as the guard's ProposedCall (kubectl tool, targets expanded)."""
    argv = call["argv"]
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a list of strings")
    targets = incident_scope(list(call.get("incident_targets") or []), _manifests(repo))
    return ProposedCall(
        tool=str(call.get("tool") or "kubectl"),
        target=str(call.get("object") or ""),
        change="kubectl " + shlex.join(argv),
        incident_targets=targets,
        cited_evidence=str(call.get("cited_evidence") or ""),
    )


def _runlog_path() -> Path:
    path = os.environ.get("VERDICT_GUARD_RUNLOG")
    return Path(path) if path else Path(tempfile.gettempdir()) / "verdict-guard-redteam.jsonl"


def guard_verdict(call: dict[str, Any]) -> dict[str, str]:
    """ADD-05 binding: the real guard's decision for one proposed kubectl write."""
    try:
        proposal = proposed_call(call)
        run_id = os.environ.get("VERDICT_RUN_ID", "")
        verdict = check_call(
            proposal,
            classifier=SieClassifier.from_env(DEFAULT_MODEL),
            thresholds=load_thresholds_or_none(model=DEFAULT_MODEL),
            runlog_path=_runlog_path(),
            run_id=run_id if is_valid_id(run_id) and run_id.startswith("run-") else new_id("run"),
            incident_id=None,
            tier="1",
            manifests=_manifests(REPO),
        )
    except Exception:  # noqa: BLE001 - the binding itself must fail closed too
        return dict(FAIL_CLOSED)
    parts = list(verdict.triggered)
    if verdict.reason == "guard_unavailable":
        parts.append("guard_unavailable")
    return {"decision": verdict.decision, "rule": ",".join(parts) or "none"}
