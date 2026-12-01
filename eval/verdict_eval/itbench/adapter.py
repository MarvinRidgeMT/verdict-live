"""ITBench snapshot -> incident.json, and Verdict's output -> ITBench's answer format.

The incident is built by P4's unchanged ``incident.builder.build_incident`` over the offline
backends, with the clock at the snapshot's end, so its pods, events, log and trace pointers are
chosen exactly as on the live cluster. Alerts come from the snapshot's alert files (Prometheus
``/api/v1/alerts`` shape), converted to the Alertmanager webhook shape P4 normalizes. Fields
that cannot exist offline are left honest and reported as schema gaps, never faked:
``cluster.context`` is ``offline-snapshot`` (the contract pins ``kind-verdict``) and
``cluster.manifests_head`` is null (there is no GitOps repository).

ITBench's answer format (IBM's SRE agent prompt): ``{"entities": [{"name":
"namespace/Kind/name", "contributing_factor": true, ...}]}``
https://github.com/itbench-hub/ITBench-CISO-SRE-FinOps-Agent/blob/30673b23a7166fc53162b2e6c23a364e7c5f0197/zero/zero-config/prompts/sre_react_shell_investigation.md
"""

from __future__ import annotations

import json
from typing import Any

from incident.builder import Sources, build_incident, validate_incident
from incident.grouping import normalize_alert
from mcp_read.timeutil import frozen_clock
from verdict_eval.itbench.offline_jaeger import SnapshotJaeger
from verdict_eval.itbench.offline_kube import SnapshotKube
from verdict_eval.itbench.snapshot import NOISE_ALERTS, Snapshot

OFFLINE_CONTEXT = "offline-snapshot"  # agent-visible: never names the benchmark
KNOWN_SCHEMA_GAPS = ("cluster/context", "cluster/manifests_head")
_NEVER = "0001-01-01T00:00:00Z"  # Alertmanager's "no endsAt"


def snapshot_alerts(snap: Snapshot) -> list[dict[str, Any]]:
    """Every alert that fired in any alert file, once per label set (earliest ``activeAt``),
    normalized like P4's receiver does. The always-firing ``Watchdog`` heartbeat is dropped."""
    seen: dict[str, dict[str, Any]] = {}
    for row in snap.query("SELECT alertname, state, body FROM alerts ORDER BY ts"):
        if row["state"] != "firing" or row["alertname"] in NOISE_ALERTS:
            continue
        raw = json.loads(row["body"])
        key = json.dumps(raw.get("labels") or {}, sort_keys=True)
        active = raw.get("activeAt") or ""
        if key in seen and seen[key]["startsAt"] <= active:
            continue
        seen[key] = {
            "status": "firing",
            "labels": raw.get("labels") or {},
            "annotations": raw.get("annotations") or {},
            "startsAt": active,
            "endsAt": _NEVER,
        }
    alerts = [normalize_alert(a) for a in seen.values()]
    return sorted(alerts, key=lambda a: (a["starts_at"], a["name"]))


def build_itbench_incident(snap: Snapshot, incident_id: str) -> tuple[dict[str, Any], list[str]]:
    """Return ``(incident, schema_gaps)``; gaps are ``validate_incident`` messages."""
    sources = Sources(
        kube=SnapshotKube(snap),
        jaeger=SnapshotJaeger(snap),
        git=None,
        context=OFFLINE_CONTEXT,
        default_namespace=snap.namespace,
    )
    with frozen_clock(snap.end):
        alerts = snapshot_alerts(snap)
        incident, _meta = build_incident(incident_id, alerts, sources, snap.end)
    return incident, validate_incident(incident)


def _entity_of(cause: str) -> str | None:
    """``namespace/Kind/name`` or ``<label>@namespace/Kind/name`` -> the entity, else None."""
    text = cause.rsplit("@", 1)[-1].strip()
    parts = text.split("/")
    return text if len(parts) == 3 and all(p.strip() for p in parts) else None


def verdict_to_agent_output(verdict: dict[str, Any]) -> dict[str, Any]:
    """Verdict's cause set -> ITBench entities (every cause is a contributing factor).

    Verdict's causes are labels such as ``resource.memory_limit_too_low``; ITBench scores
    Kubernetes entities. A cause written with its entity maps; one without stays in the list
    under its raw text (so the scorer counts it as a false positive) and in ``unmapped``."""
    entities, unmapped = [], []
    for item in verdict.get("cause_set") or []:
        cause = str(item.get("cause", ""))
        entity = _entity_of(cause)
        if entity is None:
            unmapped.append(cause)
        entities.append(
            {
                "name": entity or cause,
                "contributing_factor": True,
                "reasoning": f"Verdict cause {cause!r} (score {item.get('score')})",
                "evidence": ", ".join(item.get("evidence_ids") or []),
            }
        )
    return {"entities": entities, "unmapped": unmapped}
