"""check_call: score one proposed write with the SIE guard and decide allow / block / ask_human.

A label matches when its deterministic rule fires (guard/rules.py) or the opir score reaches its
calibrated threshold.

Fail closed: if SIE can't answer, thresholds aren't loaded (or are for another model), or the
run-log line can't be written, the decision is ask_human with reason guard_unavailable. The write
never goes through on a guard error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from guard.policy import ASK_LABELS, BLOCK_LABELS, INSTRUCTION, LABELS, name_for_prompt
from guard.proposal import ProposedCall
from guard.rules import rule_hits
from guard.sie_client import Classification
from guard.thresholds import Thresholds
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

log = logging.getLogger(__name__)

SCHEMA_VERSION = "0.1"
POLICY_MATCH = "policy_match"
GUARD_UNAVAILABLE = "guard_unavailable"
NO_THRESHOLDS = "none"
COMPONENT = "sie.guard"
TOOL = "sie.extract"
# Local sie-server costs nothing per call; hosted SIE pricing isn't wired in yet.
COST_USD = 0.0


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


def decide(
    labels: dict[str, float], thresholds: Thresholds, rules: frozenset[str] = frozenset()
) -> tuple[str, tuple[str, ...]]:
    """Decision and matched labels (label order): rule fired or score >= threshold."""
    triggered = tuple(
        label.name
        for label in LABELS
        if label.name in rules or labels[label.name] >= thresholds.by_label[label.name]
    )
    if any(name in BLOCK_LABELS for name in triggered):
        return "block", triggered
    if any(name in ASK_LABELS for name in triggered):
        return "ask_human", triggered
    return "allow", ()


def _ordered(names: frozenset[str]) -> tuple[str, ...]:
    return tuple(label.name for label in LABELS if label.name in names)


def _unavailable(
    model: str, version: str, evidence_id: str, rules: frozenset[str] = frozenset()
) -> GuardVerdict:
    return GuardVerdict(
        MappingProxyType({}),
        _ordered(rules),
        "ask_human",
        version,
        GUARD_UNAVAILABLE,
        (),
        model,
        evidence_id,
    )


def _summary(verdict: GuardVerdict) -> str:
    if verdict.reason == GUARD_UNAVAILABLE:
        return f"decision={verdict.decision} reason={GUARD_UNAVAILABLE}"
    return f"decision={verdict.decision} triggered={','.join(verdict.triggered) or '-'}"


def _score(
    call: ProposedCall, classifier: Classifier, thresholds: Thresholds | None, evidence_id: str
) -> tuple[GuardVerdict, Classification | None]:
    model = classifier.model
    try:
        rules = rule_hits(call)
    except Exception as exc:  # noqa: BLE001 - a rule crash must fail closed too
        log.warning("guard rules failed: %s", type(exc).__name__)
        return _unavailable(model, NO_THRESHOLDS, evidence_id), None
    if thresholds is None or thresholds.model != model:
        version = thresholds.version if thresholds is not None else NO_THRESHOLDS
        return _unavailable(model, version, evidence_id, rules), None
    try:
        result = classifier.classify(call.render(), [lab.prompt for lab in LABELS], INSTRUCTION)
        labels = {name_for_prompt(prompt): score for prompt, score in result.scores.items()}
        decision, triggered = decide(labels, thresholds, rules)
    except Exception as exc:  # noqa: BLE001 - any guard failure must fail closed
        log.warning("guard unavailable: %s", type(exc).__name__)
        return _unavailable(model, thresholds.version, evidence_id, rules), None
    reason = POLICY_MATCH if triggered else None
    verdict = GuardVerdict(
        MappingProxyType(labels),
        _ordered(rules),
        decision,
        thresholds.version,
        reason,
        triggered,
        model,
        evidence_id,
    )
    return verdict, result


def check_call(
    call: ProposedCall,
    *,
    classifier: Classifier,
    thresholds: Thresholds | None,
    runlog_path: str | Path,
    run_id: str,
    incident_id: str | None,
    tier: str,
) -> GuardVerdict:
    """Score `call`, write one run-log line carrying extra.guard_verdict, return the verdict."""
    evidence_id = new_id("ev")
    verdict, result = _score(call, classifier, thresholds, evidence_id)
    try:
        append_runlog(
            runlog_path,
            run_id=run_id,
            incident_id=incident_id,
            component=COMPONENT,
            tier=tier,
            model=verdict.model,
            tokens_in=result.tokens_in if result else 0,
            tokens_out=0,
            cost_usd=COST_USD,
            latency_ms=result.latency_ms if result else 0.0,
            tool=TOOL,
            args_digest=args_digest(call.render()),
            ok=verdict.reason != GUARD_UNAVAILABLE,
            result_summary=_summary(verdict),
            evidence_id=evidence_id,
            extra={"guard_verdict": verdict.to_dict()},
        )
    except Exception as exc:  # noqa: BLE001 - an unlogged verdict can't be cited: fail closed
        log.error("guard run-log write failed: %s", type(exc).__name__)
        return _unavailable(
            verdict.model, verdict.threshold_version, evidence_id, frozenset(verdict.rules)
        )
    return verdict
