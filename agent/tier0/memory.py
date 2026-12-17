"""Incident memory for routing: has this playbook already fixed a near-identical incident?

Tier 0 only reads memory. Entries are written after a *verified* fix on a train run (S4's
report step, or Abhinav's store once it lands), and the store is frozen for held-out evaluation,
so memory can never learn from the test set.

Learn from approval (opt-in; docs/demo/learn-from-approval.md): with
`tier0.learn_from_approvals: true` in the agent config, or VERDICT_MEMORY_LEARN=1 (the env wins
both ways), route() also asks LearnedMemory for a fix that a person approved and verify
confirmed on an incident with the same `incident_signature`. Off by default and forced off by
every eval harness (the SUT adapter, the Tier 1 gate run and the threshold calibration).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agent.tier0 import facts as F

LEARN_ENV = "VERDICT_MEMORY_LEARN"
_ON = ("1", "true", "on", "yes")
_OFF = ("0", "false", "off", "no")


@dataclass(frozen=True)
class MemoryHit:
    incident_id: str
    playbook_id: str


class IncidentMemory(Protocol):
    def lookup(self, signature: dict[str, str]) -> MemoryHit | None: ...


SIGNATURE_KEYS = ("playbook_id", "cause", "target_kind", "target_name", "container")


def signature(playbook_id: str, cause: str, target: dict[str, str]) -> dict[str, str]:
    """Near-identical = same playbook, same cause, same workload and container."""
    return {
        "playbook_id": playbook_id,
        "cause": cause,
        "target_kind": target["kind"],
        "target_name": target["name"],
        "container": target.get("container", ""),
    }


class JsonlMemory:
    """One JSON object per line: the signature keys, `incident_id` and `verified`."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def lookup(self, sig: dict[str, str]) -> MemoryHit | None:
        if not self.path.is_file():
            return None
        hit = None
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if row.get("verified") is True and all(
                row.get(k, "") == sig.get(k, "") for k in SIGNATURE_KEYS
            ):
                hit = MemoryHit(
                    incident_id=str(row.get("incident_id", "")), playbook_id=sig["playbook_id"]
                )
        return hit


# --- learn from approval (opt-in) -----------------------------------------------------------


def learn_enabled(config: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> bool:
    """VERDICT_MEMORY_LEARN (1/true/on/yes or 0/false/off/no) wins; otherwise the config's
    tier0.learn_from_approvals, which must be exactly `true`. Anything else is off."""
    env = os.environ if environ is None else environ
    raw = str(env.get(LEARN_ENV, "")).strip().lower()
    if raw in _ON:
        return True
    if raw:  # 0/false/off/no, or a value we don't understand: off
        return False
    return (config.get("tier0") or {}).get("learn_from_approvals", False) is True


# Facts that describe *what* is wrong, not how much: counts become "seen at all", and values
# that drift between two runs of the same failure (restart counts, limits, images) are left out.
_SIGNATURE_FACTS = (
    "container.lastState.terminated.reason",
    "container.lastState.terminated.exitCode",
    "container.state.waiting.reason",
    "container.ready",
    "events.probe_failed",
    "events.liveness_failed",
    "events.image_not_found",
    "probe.explains_state",
    "evidence.oom_killed",
    "log.missing_env_var",
    "service.no_endpoints",
    "workload.containers_waiting",
    "workload.pods_not_ready",
)


def _norm(key: str, value: Any) -> Any:
    if value is None or isinstance(value, bool | str):
        return value
    if key.endswith("exitCode") and isinstance(value, int):
        return value
    if isinstance(value, int | float):
        return value > 0
    return str(value)


def alert_services(incident: Mapping[str, Any]) -> set[str]:
    """Every boutique service named by a firing alert, whatever the alert's name."""
    out = set()
    for a in incident.get("alerts", []):
        labels = a.get("labels") or {}
        if a.get("status") == "firing" and labels.get("namespace", F.NAMESPACE) == F.NAMESPACE:
            if labels.get("service"):
                out.add(str(labels["service"]))
    return out


def symptomatic(facts: Mapping[str, Any]) -> bool:
    """A workload or Service that shows a failure of its own (not Ready, waiting, terminated,
    pods not ready, no endpoints)."""
    return bool(
        facts.get("container.ready") is False
        or facts.get("container.state.waiting.reason")
        or facts.get("container.lastState.terminated.reason")
        or (facts.get("workload.pods_not_ready") or 0) > 0
        or facts.get("service.no_endpoints")
    )


def incident_signature(incident: Mapping[str, Any], evidence: Mapping[str, Any]) -> str:
    """`sig-` + 24 hex: a hash of the incident's public symptoms. Two incidents get the same
    signature when the same alerts fire on the same services and every alerting workload shows
    the same kind of failure (same termination/waiting reasons, same events seen, same missing
    variable). Built from incident.json and evidence.json only; no ids, times or counts."""
    inc, ev = dict(incident), dict(evidence)
    alerts = sorted(
        {
            (str(a.get("name")), str((a.get("labels") or {}).get("service") or ""))
            for a in inc.get("alerts", [])
            if a.get("status") == "firing"
        }
    )
    alerting = alert_services(inc)
    try:
        cands = F.candidates(inc, ev)
    except Exception:  # noqa: BLE001 - a signature must never crash routing
        cands = []
    targets = sorted(
        {
            (
                c.target.get("kind", ""),
                c.target.get("name", ""),
                c.target.get("container", ""),
                json.dumps(
                    {k: _norm(k, c.facts.get(k)) for k in _SIGNATURE_FACTS if k in c.facts},
                    sort_keys=True,
                ),
            )
            for c in cands
            if c.target.get("name") in alerting or symptomatic(c.facts)
        }
    )
    blob = json.dumps({"alerts": alerts, "targets": targets}, sort_keys=True)
    return "sig-" + hashlib.sha256(blob.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class LearnedFix:
    """A fix a person approved and verify confirmed on a past incident with this signature."""

    incident_id: str
    signature: str
    cause_label: str
    target: dict[str, str]  # {kind, name, namespace}
    action: str  # patch | resync | revert
    patch: str = ""
    revert_sha: str | None = None
    verify_contract: str | None = None


class LearnedMemory:
    """Reads the runtime incident store (evidence.memory, memory-incidents.json) for an
    approved and verified fix with exactly this signature."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None

    def lookup(self, sig: str) -> LearnedFix | None:
        from evidence.memory import learned_fix  # noqa: PLC0415 - opt-in path only

        found = learned_fix(sig, path=self.path)
        if not found:
            return None
        return LearnedFix(
            incident_id=found["incident_id"],
            signature=found["signature"],
            cause_label=found["cause_label"],
            target=dict(found["target"]),
            action=found["action"],
            patch=found.get("patch") or "",
            revert_sha=found.get("revert_sha"),
            verify_contract=found.get("verify_contract"),
        )
