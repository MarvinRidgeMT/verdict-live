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


@dataclass(frozen=True)
class Claim:
    claim_id: str
    kind: str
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
                )
            )
    return out
