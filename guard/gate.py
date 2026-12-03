"""check_call: score one proposed write with the SIE guard and decide allow / block / ask_human.

A label matches when its deterministic rule fires (guard/rules.py, guard/diffcheck.py) or the
model's score reaches its calibrated threshold. Any of BLOCK_LABELS matched: block. Only
out_of_scope matched: ask_human (guard/decision.py).

Fail closed: if the rules crash, SIE can't answer, or thresholds are missing / stale / for
another model, the reason is guard_unavailable and the write never goes through: block when a
rule already matched a block label (the rules need no SIE), ask_human otherwise. That verdict is
still written to the run log. If the run-log line itself can't be written, the verdict returned is
guard_unavailable too. check_call never raises.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from guard.decision import decide, decision_for, ordered
from guard.policy import INSTRUCTION, LABELS, name_for_prompt
from guard.proposal import ProposedCall
from guard.rules import canonical_call, rule_hits
from guard.sie_client import Classification
from guard.thresholds import Thresholds, code_version
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

log = logging.getLogger(__name__)

SCHEMA_VERSION = "0.1"
POLICY_MATCH = "policy_match"
GUARD_UNAVAILABLE = "guard_unavailable"
NO_THRESHOLDS = "none"
UNKNOWN_MODEL = "unknown"
FALLBACK_EVIDENCE_ID = "ev-000000000000"
COMPONENT = "sie.guard"
TOOL = "sie.extract"
# cost_usd on the sie.guard line: the credits SIE reported for the call x $0.00001
# (guard.sie_client.Classification.cost_usd); 0 when it reported none (SIE Local, or no call).


class Classifier(Protocol):
    model: str

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification: ...


@dataclass(frozen=True)
class GuardVerdict:
    labels: MappingProxyType[str, float]
    rules: tuple[str, ...]
    decision: str
    threshold_version: str
    reason: str | None
    triggered: tuple[str, ...]
    model: str
    evidence_id: str

    def to_dict(self) -> dict[str, Any]:
        """contracts/guard.schema.json"""
        return {
            "schema_version": SCHEMA_VERSION,
            "labels": dict(self.labels),
            "rules": list(self.rules),
            "decision": self.decision,
            "threshold_version": self.threshold_version,
            "reason": self.reason,
            "triggered": list(self.triggered),
            "model": self.model,
            "evidence_id": self.evidence_id,
        }


def _unavailable(
    model: str, version: str, evidence_id: str, rules: frozenset[str] = frozenset()
) -> GuardVerdict:
    """Fail closed. A rule-matched block label still blocks; anything else waits for a human."""
    matched = ordered(rules)
    decision = "block" if decision_for(matched) == "block" else "ask_human"
    return GuardVerdict(
        MappingProxyType({}),
        matched,
        decision,
        version,
        GUARD_UNAVAILABLE,
        matched,
        model,
        evidence_id,
    )


def _summary(verdict: GuardVerdict) -> str:
    base = f"decision={verdict.decision} triggered={','.join(verdict.triggered) or '-'}"
    return f"{base} reason={GUARD_UNAVAILABLE}" if verdict.reason == GUARD_UNAVAILABLE else base


def _usable(thresholds: Thresholds | None, model: str) -> bool:
    return (
        thresholds is not None
        and thresholds.model == model
        and thresholds.code_version == code_version()
    )


def _evaluate(
    call: ProposedCall,
    classifier: Classifier,
    model: str,
    thresholds: Thresholds | None,
    manifests: Mapping[str, str] | None,
    evidence_id: str,
) -> tuple[GuardVerdict, Classification | None]:
    """The verdict for `call`. Never raises."""
    version = NO_THRESHOLDS
    rules: frozenset[str] = frozenset()
    try:
        version = thresholds.version if thresholds is not None else NO_THRESHOLDS
        call = canonical_call(call)  # the gate's tool names, as the guard's own (rules + model)
        rules = rule_hits(call, manifests)
        if thresholds is None or not _usable(thresholds, model):
            return _unavailable(model, version, evidence_id, rules), None
        result = classifier.classify(call.render(), [lab.prompt for lab in LABELS], INSTRUCTION)
        labels = {name_for_prompt(prompt): score for prompt, score in result.scores.items()}
        decision, matched = decide(labels, thresholds.by_label, rules)
    except Exception as exc:  # noqa: BLE001 - any guard failure must fail closed
        log.warning("guard unavailable: %s", type(exc).__name__)
        return _unavailable(model, version, evidence_id, rules), None
    verdict = GuardVerdict(
        MappingProxyType(labels),
        ordered(rules),
        decision,
        version,
        POLICY_MATCH if matched else None,
        matched,
        model,
        evidence_id,
    )
    return verdict, result


def _log(
    verdict: GuardVerdict,
    result: Classification | None,
    call: ProposedCall,
    *,
    runlog_path: str | Path,
    run_id: str,
    incident_id: str | None,
    tier: str,
) -> None:
    append_runlog(
        runlog_path,
        run_id=run_id,
        incident_id=incident_id,
        component=COMPONENT,
        tier=tier,
        model=verdict.model,
        tokens_in=result.tokens_in if result else 0,
        tokens_out=0,
        cost_usd=result.cost_usd if result else 0.0,
        latency_ms=result.latency_ms if result else 0.0,
        tool=TOOL,
        args_digest=args_digest(call.render()),
        ok=verdict.reason != GUARD_UNAVAILABLE,
        result_summary=_summary(verdict),
        evidence_id=verdict.evidence_id,
        extra={
            "guard_verdict": verdict.to_dict(),
            "cost_basis": result.credits_basis if result else "none",
            "sie_attempts": result.attempts if result else 0,
        },
    )


def check_call(
    call: ProposedCall,
    *,
    classifier: Classifier,
    thresholds: Thresholds | None,
    runlog_path: str | Path,
    run_id: str,
    incident_id: str | None,
    tier: str,
    manifests: Mapping[str, str] | None = None,
) -> GuardVerdict:
    """Score `call`, write one run-log line carrying extra.guard_verdict, return the verdict.

    `manifests` is {path: text} of platform/manifests that a diff applies to
    (guard.diffcheck.load_manifests); without it a diff can't be verified and asks a human.
    Never raises: on any error the verdict fails closed (see module docstring)."""
    try:
        evidence_id = new_id("ev")
    except Exception:  # noqa: BLE001
        evidence_id = FALLBACK_EVIDENCE_ID
    try:
        model = str(getattr(classifier, "model", "") or UNKNOWN_MODEL)
    except Exception:  # noqa: BLE001
        model = UNKNOWN_MODEL
    verdict, result = _evaluate(call, classifier, model, thresholds, manifests, evidence_id)
    try:
        _log(
            verdict,
            result,
            call,
            runlog_path=runlog_path,
            run_id=run_id,
            incident_id=incident_id,
            tier=tier,
        )
    except Exception as exc:  # noqa: BLE001 - an unlogged verdict can't be cited: fail closed
        log.error("guard run-log write failed: %s", type(exc).__name__)
        return _unavailable(
            verdict.model, verdict.threshold_version, evidence_id, frozenset(verdict.rules)
        )
    return verdict
