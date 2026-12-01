"""Typed claims with sources, and the rules-only extractor used when ``VERDICT_SIE=off``.

A claim is one thing a person asserted: a symptom, a time, a scope, a suspected cause or an
action they took. Every claim keeps the exact quote and where it came from (file plus line,
transcript segment or screenshot field, plus character offsets), so a report can cite it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from evidence.human.attach import iso_z
from evidence.human.services import match_service
from evidence.human.sie import GLINER, SieCallError, SieGateway, SieUnavailable
from evidence.human.timeparse import TimeRef, normalize

KINDS = ("symptom", "time", "scope", "suspected_cause", "action_taken")
RULES_CONFIDENCE = 0.5

_CLAUSE_SPLIT = re.compile(r"[.!?;]+\s+|,\s+(?=(?:and|but|so)\b)|\s+(?=but\b)", re.IGNORECASE)
_ACTION = re.compile(
    r"\b(?:i|we|i've|we've|i'?ve|i\s+just|we\s+just|already)\s+(?:already\s+|just\s+|have\s+)?"
    r"(?:restarted|bounced|killed|deleted|rolled\s+back|scaled|redeployed|cycled|kicked)\b"
    r"|\b(?:restart|delete|rollback|bounce)\s+(?:kiya|kar\s+diya|kiye)\b",
    re.IGNORECASE,
)
_CAUSE = re.compile(
    r"\b(?:someone|somebody|who)\s+(?:changed|pushed|deployed|edited|touched|updated|modified)\b"
    r"|\bi\s+think\b|\bprobably\b|\bmaybe\b|\bcaused\s+by\b|\bbecause\s+of\b|\bmy\s+guess\b",
    re.IGNORECASE,
)
_SYMPTOM = re.compile(
    r"\b(?:down|errors?|erroring|fail(?:s|ed|ing)?|failures?|5\d\d|5xx|timeouts?|timing\s+out"
    r"|slow|lag(?:gy|ging)?|latency|crash\w*|restarting|broken|not\s+loading|unavailable"
    r"|outage|spik\w*|oom\w*|hanging|stuck)\b|\bfail\s+ho\b|\bnahi\s+chal\b",
    re.IGNORECASE,
)
_SCOPE = re.compile(
    r"\b(?:all\s+users|everyone|every\s+user|whole\s+site|entire\s+site|everything|only"
    r"|some\s+users|nobody|no\s+one|all\s+regions)\b",
    re.IGNORECASE,
)
_METRICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("restarts", re.compile(r"\b(?:crash\w*|restart\w*|oom\w*|keeps\s+dying)\b", re.I)),
    ("latency_p95", re.compile(r"\b(?:slow\w*|latency|lag\w*|timeouts?|timing\s+out|p95)\b", re.I)),
    ("error_rate", re.compile(r"\b(?:errors?|erroring|fail\w*|5\d\ds?|5xx)\b|\bfail\s+ho\b", re.I)),
    ("availability", re.compile(r"\b(?:down|unavailable|outage|not\s+loading|broken)\b", re.I)),
)
_VALUE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|ms\b|s\b|sec(?:ond)?s?\b|errors?\b)", re.IGNORECASE)


@dataclass(frozen=True)
class TextUnit:
    """One piece of human text: a chat message, a transcript segment or a screenshot answer."""

    text: str
    file: str
    ts: datetime
    tz: ZoneInfo
    locator: dict[str, Any]
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Claim:
    claim_id: str
    kind: str
    said_at: str
    service: str | None
    service_text: str | None
    time_start: str | None
    time_end: str | None
    time_text: str | None
    time_precision_s: int | None
    metric: str | None
    value: str | None
    quote: str
    confidence: float
    extractor: str
    source: dict[str, Any]
    evidence_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["evidence_ids"] = list(self.evidence_ids)
        return out


def metric_for(text: str) -> str | None:
    """Which telemetry signal a symptom phrase points at, or None."""
    for name, pattern in _METRICS:
        if pattern.search(text or ""):
            return name
    return None


def claim_id(file: str, locator: dict[str, Any], start: int, kind: str) -> str:
    """Stable, opaque id: the same quote in the same place always gets the same id."""
    key = f"{file}|{sorted(locator.items())}|{start}|{kind}"
    return "cl-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def make_claim(
    unit: TextUnit,
    *,
    kind: str,
    start: int,
    end: int,
    confidence: float,
    extractor: str,
    service: tuple[str | None, str | None],
    when: TimeRef | None,
    metric: str | None,
    value: str | None,
    evidence_ids: tuple[str, ...] = (),
) -> Claim:
    if kind not in KINDS:
        raise ValueError(f"unknown claim kind {kind!r}")
    return Claim(
        claim_id=claim_id(unit.file, unit.locator, start, kind),
        kind=kind,
        said_at=iso_z(unit.ts),
        service=service[0],
        service_text=service[1],
        time_start=iso_z(when.start) if when and when.start else None,
        time_end=iso_z(when.end) if when and when.end else None,
        time_text=when.text if when else None,
        time_precision_s=when.precision_s if when else None,
        metric=metric,
        value=value,
        quote=unit.text[start:end],
        confidence=round(confidence, 3),
        extractor=extractor,
        source={
            "file": unit.file,
            "offset_or_segment": {**unit.locator, "char_start": start, "char_end": end},
        },
        evidence_ids=evidence_ids,
    )


def clauses(text: str) -> list[tuple[int, int]]:
    """Character spans of clauses (sentences, ", and ..." and " but ..." parts), trimmed."""
    spans, pos = [], 0
    for m in [*_CLAUSE_SPLIT.finditer(text), None]:
        end = m.start() if m else len(text)
        chunk = text[pos:end]
        lead = len(chunk) - len(chunk.lstrip())
        stripped = chunk.strip().rstrip(".!?,;")
        if stripped:
            spans.append((pos + lead, pos + lead + len(stripped)))
        pos = m.end() if m else len(text)
    return spans


def classify(clause: str, has_time: bool) -> str | None:
    """Rules-only claim kind for one clause, most specific first."""
    if _ACTION.search(clause):
        return "action_taken"
    if _CAUSE.search(clause):
        return "suspected_cause"
    if _SYMPTOM.search(clause):
        return "symptom"
    if _SCOPE.search(clause):
        return "scope"
    return "time" if has_time else None


def value_in(text: str) -> str | None:
    m = _VALUE.search(text or "")
    return m.group(0).strip() if m else None


def rules_extract(units: list[TextUnit]) -> list[Claim]:
    """Keyword and regex extraction, no model: at most one claim per clause."""
    out: list[Claim] = []
    for unit in units:
        inherited: tuple[str | None, str | None] = (None, None)
        for start, end in clauses(unit.text):
            clause = unit.text[start:end]
            when = normalize(clause, unit.ts, unit.tz)
            kind = classify(clause, when is not None)
            service = match_service(clause)
            if service == (None, None):
                service = inherited
            else:
                inherited = service
            if kind is None:
                continue
            out.append(
                make_claim(
                    unit,
                    kind=kind,
                    start=start,
                    end=end,
                    confidence=RULES_CONFIDENCE,
                    extractor="rules",
                    service=service,
                    when=when,
                    metric=metric_for(clause) if kind == "symptom" else None,
                    value=value_in(clause),
                    evidence_ids=unit.evidence_ids,
                )
            )
    return out


# GLiNER2 labels mode returns score + start/end per span (https://superlinked.com/docs/extract/);
# schema mode would drop both, so we use labels.
LABELS = [
    "symptom",
    "time reference",
    "scope",
    "suspected cause",
    "action taken",
    "service name",
    "metric",
    "value",
]
KIND_LABELS = {
    "symptom": "symptom",
    "scope": "scope",
    "suspected cause": "suspected_cause",
    "action taken": "action_taken",
}
MIN_SCORE = 0.5


def _locate(text: str, span: dict[str, Any]) -> tuple[int, int] | None:
    start, end = span.get("start"), span.get("end")
    if isinstance(start, int) and isinstance(end, int) and text[start:end] == span.get("text"):
        return start, end
    found = text.find(str(span.get("text") or ""))
    if found < 0 or not span.get("text"):
        return None
    return found, found + len(span["text"])


def _clause_of(spans: list[tuple[int, int]], pos: int) -> tuple[int, int] | None:
    for start, end in spans:
        if start <= pos < end:
            return start, end
    return None


def _service_for(unit: TextUnit, clause: str, names: list[str]) -> tuple[str | None, str | None]:
    for name in names:
        found = match_service(name)
        if found != (None, None):
            return found
        if name.strip():
            return None, name.strip()
    found = match_service(clause)
    return found if found != (None, None) else match_service(unit.text)


def _when(unit: TextUnit, clause: str, times: list[str]) -> TimeRef | None:
    for said in times:
        ref = normalize(said, unit.ts, unit.tz)
        if ref is not None:
            return ref
    return normalize(clause, unit.ts, unit.tz)


def _gliner_unit(gw: SieGateway, unit: TextUnit) -> list[Claim]:
    result, evidence_id = gw.call(
        "sie.extract", GLINER, unit.text.encode("utf-8"), {"text": unit.text}, labels=LABELS
    )
    spans = clauses(unit.text)
    grouped: dict[tuple[int, int], dict[str, list[tuple[dict[str, Any], tuple[int, int]]]]] = {}
    for span in result.get("entities") or []:
        if float(span.get("score") or 0) < MIN_SCORE:
            continue
        where = _locate(unit.text, span)
        if where is None:
            continue
        clause = _clause_of(spans, where[0]) or where
        grouped.setdefault(clause, {}).setdefault(str(span.get("label")), []).append((span, where))
    out: list[Claim] = []
    ev = (*unit.evidence_ids, evidence_id)
    for (start, end), labels in sorted(grouped.items()):
        clause = unit.text[start:end]
        names = [s["text"] for s, _ in labels.get("service name", [])]
        when = _when(unit, clause, [s["text"] for s, _ in labels.get("time reference", [])])
        metrics = [s["text"] for s, _ in labels.get("metric", [])]
        values = [s["text"] for s, _ in labels.get("value", [])]
        kinds = [(KIND_LABELS[k], s) for k in KIND_LABELS for s, _ in labels.get(k, [])]
        if not kinds and labels.get("time reference"):
            best = max(labels["time reference"], key=lambda sw: sw[0]["score"])[0]
            kinds = [("time", best)]
        seen: set[str] = set()
        for kind, span in kinds:
            if kind in seen:
                continue
            seen.add(kind)
            out.append(
                make_claim(
                    unit,
                    kind=kind,
                    start=start,
                    end=end,
                    confidence=float(span["score"]),
                    extractor="gliner2",
                    service=_service_for(unit, clause, names),
                    when=when,
                    metric=(metric_for(" ".join(metrics)) or metric_for(clause))
                    if kind == "symptom"
                    else None,
                    value=values[0] if values else value_in(clause),
                    evidence_ids=ev,
                )
            )
    return out


def gliner_extract(gw: SieGateway, units: list[TextUnit]) -> list[Claim]:
    """SIE GLiNER2 per unit (cached by text). A unit whose call fails falls back to the rules,
    marked ``extractor: "rules"``, so one bad call never drops a person's report."""
    out: list[Claim] = []
    for unit in units:
        try:
            out.extend(_gliner_unit(gw, unit))
        except (SieCallError, SieUnavailable):
            out.extend(rules_extract([unit]))
    return out
