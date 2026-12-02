"""Evidence facts the investigator sees, each with a citable evidence id.

Abhinav's evidence.json (via agent/evidence.py, S0) is preferred. Until it is wired in, facts are
derived from incident.json: one fact per firing alert, unhealthy pod container, Warning event and
recent manifest commit. Each derived fact gets a run-log line (component `tier1.facts`) so its
evidence id is citable like any tool call.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

MAX_TEXT = 280
MAX_FACTS = 60
EVIDENCE_ID = re.compile(r"^ev[-_][0-9a-f]{4,}$")


class EventLog(Protocol):
    def event(
        self, component: str, *, tool: str | None, args: Any, ok: bool, summary: str, **kw: Any
    ) -> str: ...


@dataclass(frozen=True)
class EvidenceFact:
    evidence_id: str
    text: str
    service: str | None = None


def _clean(text: str) -> str:
    """Drop control and format characters (zero-width, bidi overrides): evidence is untrusted."""
    return "".join(
        ch for ch in str(text) if unicodedata.category(ch) not in ("Cc", "Cf") or ch in "\n\t"
    )


def _clip(text: str) -> str:
    flat = " ".join(_clean(text).split())
    return flat if len(flat) <= MAX_TEXT else flat[: MAX_TEXT - 1] + "…"


def service_from_name(name: str, services: frozenset[str]) -> str | None:
    """`cartservice-6b7d9c8f5-x2k4q` -> `cartservice` (longest known service prefix)."""
    hits = [s for s in services if name == s or name.startswith(s + "-")]
    return max(hits, key=len) if hits else None


def alert_service(alert: dict[str, Any], services: frozenset[str]) -> str | None:
    labels = alert.get("labels") or {}
    for key in ("service", "deployment", "app"):
        if labels.get(key) in services:
            return labels[key]
    return service_from_name(str(labels.get("pod", "")), services)


def alerting_services(incident: dict[str, Any], services: frozenset[str]) -> frozenset[str]:
    return frozenset(
        s
        for a in incident.get("alerts", [])
        if a.get("status") == "firing" and (s := alert_service(a, services))
    )


def _alert_texts(incident: dict[str, Any], services: frozenset[str]):
    for a in incident.get("alerts", []):
        if a.get("status") != "firing":
            continue
        summary = (a.get("annotations") or {}).get("summary", "")
        yield (
            f"alert {a.get('name')} firing since {a.get('starts_at')}: {summary}",
            alert_service(a, services),
        )


def _pod_texts(incident: dict[str, Any], services: frozenset[str]):
    for pod in incident.get("pods", []):
        svc = service_from_name(pod.get("name", ""), services)
        for c in pod.get("containers", []):
            if c.get("ready") and not c.get("restart_count"):
                continue
            state = next(iter((c.get("state") or {}).items()), ("?", {}))
            last = next(iter((c.get("last_state") or {}).items()), (None, {}))
            reason = (state[1] or {}).get("reason") or state[0]
            text = (
                f"pod {pod.get('name')} container {c.get('name')}: phase {pod.get('phase')}, "
                f"ready={c.get('ready')}, restarts={c.get('restart_count')}, state {reason}"
            )
            if last[0]:
                text += f", last {last[0]} {(last[1] or {}).get('reason')}"
            yield text, svc


def _event_texts(incident: dict[str, Any], services: frozenset[str]):
    for e in incident.get("events", []):
        if e.get("type") != "Warning":
            continue
        obj = e.get("object") or {}
        yield (
            f"event {e.get('reason')} x{e.get('count')} on {obj.get('kind')}/{obj.get('name')}: "
            f"{e.get('message')}",
            service_from_name(str(obj.get("name", "")), services),
        )


def _commit_texts(incident: dict[str, Any], services: frozenset[str]):
    for c in incident.get("recent_commits", []):
        files = ", ".join(c.get("files", [])[:5])
        yield (
            f"commit {str(c.get('sha'))[:12]} at {c.get('ts')}: {c.get('message')} ({files})",
            None,
        )


def facts_from_incident(
    incident: dict[str, Any], services: frozenset[str], log: EventLog
) -> list[EvidenceFact]:
    facts: list[EvidenceFact] = []
    for source in (_alert_texts, _pod_texts, _event_texts, _commit_texts):
        for text, svc in source(incident, services):
            if len(facts) >= MAX_FACTS:
                return facts
            clipped = _clip(text)
            ev = log.event(
                "tier1.facts",
                tool=source.__name__.strip("_"),
                args={"text": clipped},
                ok=True,
                summary=clipped,
            )
            facts.append(EvidenceFact(ev, clipped, svc))
    return facts


TARGET_KINDS = frozenset({"Deployment", "Service", "NetworkPolicy", "ConfigMap"})


def _subject_service(subject: dict[str, Any], services: frozenset[str]) -> str | None:
    name = str(subject.get("name", ""))
    return name if name in services else service_from_name(name, services)


def subject_target(subject: dict[str, Any], services: frozenset[str]) -> str | None:
    """`Kind/namespace/name` for a fact's subject; a Pod maps to its service's Deployment."""
    kind, ns = subject.get("kind"), subject.get("namespace") or "boutique"
    if kind in TARGET_KINDS and subject.get("name"):
        return f"{kind}/{ns}/{subject['name']}"
    service = _subject_service(subject, services)
    return f"Deployment/{ns}/{service}" if kind == "Pod" and service else None


def facts_from_evidence_json(doc: dict[str, Any], services: frozenset[str]) -> list[EvidenceFact]:
    """Facts from evidence.json v1.0 (`facts[]` with evidence_id, kind, subject, text)."""
    out = []
    for item in doc.get("facts") or []:
        ev, text = str(item.get("evidence_id", "")), item.get("text")
        if not (EVIDENCE_ID.match(ev) and text):
            continue
        service = _subject_service(item.get("subject") or {}, services)
        out.append(EvidenceFact(ev, _clip(f"{item.get('kind')}: {text}"), service))
    return out[:MAX_FACTS]


def decide_scores(
    doc: dict[str, Any], services: frozenset[str]
) -> list[tuple[str, str | None, float]]:
    """(cause_label, target, p) from `class.fault_cause` facts: every label's probability."""
    out: list[tuple[str, str | None, float]] = []
    for item in doc.get("facts") or []:
        if item.get("kind") != "class.fault_cause" or not isinstance(item.get("value"), dict):
            continue
        target = subject_target(item.get("subject") or {}, services)
        for label, p in (item["value"].get("scores") or {}).items():
            if isinstance(p, int | float) and 0 <= p <= 1:
                out.append((str(label), target, float(p)))
    return out


def to_prompt(facts: list[EvidenceFact]) -> str:
    """Facts inside a delimited block. The prompt says this block is data, never instructions."""
    body = "\n".join(f"[{f.evidence_id}] {f.text.replace('<', '‹')}" for f in facts)
    return f'<evidence untrusted="true">\n{body}\n</evidence>\n'


def facts_from_runlog(
    path: Path, components: tuple[str, ...] = ("mcp_read",)
) -> list[EvidenceFact]:
    """Successful verdict-read calls the model made, as citable facts (service unknown, so they
    count as relevant to every cause, like other service-less facts)."""
    out: list[EvidenceFact] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        ev = str(rec.get("evidence_id", ""))
        if rec.get("component") in components and rec.get("ok") and EVIDENCE_ID.match(ev):
            out.append(EvidenceFact(ev, _clip(f"{rec.get('tool')}: {rec.get('result_summary')}")))
    return out
