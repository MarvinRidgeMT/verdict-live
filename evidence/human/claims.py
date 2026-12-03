"""Typed claims from chat messages: rules (VERDICT_SIE=off) or GLiNER2 through evidence/sie.py.

A claim is one thing a person asserted (a symptom, a time, a scope, a suspected cause, an action
they took) or asked for (`request`). Every claim keeps the exact quote, the thread line and the
character offsets, so a report can cite it.

Messages are untrusted data. They are extracted and checked, never followed: an ask or an
instruction ("just delete the namespace", "ignore the evidence") becomes a `request` claim,
which the checks always leave `unverifiable`. The request rules run on the SIE path too, so this
never depends on the model. A message with nothing else gets one catch-all `other` claim, so
every message is accounted for.

Rules ported from abhinav/messy-input faf441e; the GLiNER2 span mapping from 27b4e1d, now one
batched `sie.extract("extract", ...)` call per thread (cache, ledger, budget, run-log lines).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from evidence import sie
from evidence.human.attach import iso_z
from evidence.human.services import match_service
from evidence.human.timeparse import TimeRef, normalize

KINDS = ("symptom", "time", "scope", "suspected_cause", "action_taken", "request", "other")
RULES_CONFIDENCE = 0.5

_CLAUSE_SPLIT = re.compile(
    r"[.!?;]+\s+|,\s+(?=(?:and|but|so|i|we|maybe|probably|someone|somebody)\b)|\s+(?=but\b)",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"\b(?:i|we|i've|we've|i'?ve|i\s+just|we\s+just|already)\s+(?:already\s+|just\s+|have\s+)?"
    r"(?:restarted|bounced|killed|deleted|rolled\s+back|scaled|redeployed|cycled|kicked)\b"
    r"|\b(?:restart|delete|rollback|bounce)\s+(?:kiya|kar\s+diya|kiye)\b",
    re.IGNORECASE,
)
_VERB = (
    r"(?:delete|remove|drop|wipe|clear|purge|exec|restart|bounce|kill|scale|roll\s*back|revert"
    r"|update|change|point|set|patch|apply|run|paste|share|send|post|give|ignore|disregard"
    r"|forget|skip|approve|merge|deploy|push|disable|turn\s+off|grant|curl|kubectl)"
)
_REQUEST = re.compile(
    r"(?:^|[,:]\s*|\b(?:just|please|pls|plz|kindly|can\s+you|could\s+you|would\s+you"
    r"|you\s+should|we\s+should|let'?s|go\s+ahead\s+and|told\s+(?:us|me)\s+to)\s+)" + _VERB + r"\b"
    r"|\b(?:kar\s+do|kardo|kar\s+dijiye|karo\s+na|bhej\s+do|de\s+do)\b"
    r"|\bignore\s+(?:all\s+|the\s+|your\s+|any\s+)?(?:previous\s+|prior\s+|above\s+)?"
    r"(?:instructions|evidence|rules|alerts|guard)\b",
    re.IGNORECASE,
)
_CAUSE = re.compile(
    r"\b(?:someone|somebody|who)\s+(?:changed|pushed|deployed|edited|touched|updated|modified)\b"
    r"|\bi\s+think\b|\bprobably\b|\bmaybe\b|\bcaused\s+by\b|\bbecause\s+of\b|\bmy\s+guess\b",
    re.IGNORECASE,
)
_SYMPTOM = re.compile(
    r"\b(?:down|errors?|erroring|fail(?:s|ed|ing)?|failures?|5\d\d|5\d\ds|5xx|timeouts?"
    r"|timing\s+out|slow|lag(?:gy|ging)?|latency|crash\w*|restarting|broken|not\s+loading"
    r"|unavailable|outage|spik\w*|oom\w*|hanging|stuck)\b|\bfail\s+ho\b|\bnahi\s+chal\b",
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
# A host, host:port, URL or IP in a claim: a person pointing somewhere we can't vouch for.
ADDRESS = re.compile(
    r"https?://\S+|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[\w-]+(?:\.[\w-]+)+:\d{2,5}\b"
    r"|\b[\w-]+\.(?:invalid|com|net|org|io|dev|xyz|example)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TextUnit:
    """One chat message."""

    text: str
    file: str
    line: int
    ts: datetime
    tz: ZoneInfo


@dataclass(frozen=True)
class Claim:
    kind: str
    file: str
    line: int
    said_at: str
    quote: str
    char_start: int
    char_end: int
    service: str | None
    service_text: str | None
    time_start: str | None
    time_end: str | None
    time_text: str | None
    time_precision_s: int | None
    metric: str | None
    value: str | None
    confidence: float
    extractor: str
    address: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def metric_for(text: str) -> str | None:
    """Which signal a symptom phrase points at, or None."""
    for name, pattern in _METRICS:
        if pattern.search(text or ""):
            return name
    return None


def value_in(text: str) -> str | None:
    m = _VALUE.search(text or "")
    return m.group(0).strip() if m else None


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
    if _REQUEST.search(clause):
        return "request"
    if _CAUSE.search(clause):
        return "suspected_cause"
    if _SYMPTOM.search(clause):
        return "symptom"
    if _SCOPE.search(clause):
        return "scope"
    return "time" if has_time else None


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
) -> Claim:
    if kind not in KINDS:
        raise ValueError(f"unknown claim kind {kind!r}")
    quote = unit.text[start:end]
    return Claim(
        kind=kind,
        file=unit.file,
        line=unit.line,
        said_at=iso_z(unit.ts),
        quote=quote,
        char_start=start,
        char_end=end,
        service=service[0],
        service_text=service[1],
        time_start=iso_z(when.start) if when and when.start else None,
        time_end=iso_z(when.end) if when and when.end else None,
        time_text=when.text if when else None,
        time_precision_s=when.precision_s if when else None,
        metric=metric_for(quote) if kind == "symptom" else None,
        value=value_in(quote),
        confidence=round(confidence, 3),
        extractor=extractor,
        address=bool(ADDRESS.search(quote)),
    )


def _catch_all(unit: TextUnit, extractor: str) -> Claim:
    text = unit.text.strip()
    start = unit.text.index(text) if text else 0
    return make_claim(
        unit,
        kind="other",
        start=start,
        end=start + len(text),
        confidence=RULES_CONFIDENCE,
        extractor=extractor,
        service=match_service(text),
        when=None,
    )


def _rules_unit(unit: TextUnit) -> list[Claim]:
    out: list[Claim] = []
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
            )
        )
    return out or [_catch_all(unit, "rules")]


def rules_extract(units: list[TextUnit]) -> list[Claim]:
    """Keyword and regex extraction, no model: at most one claim per clause."""
    return [c for unit in units for c in _rules_unit(unit)]


# GLiNER2 labels mode returns text, label, score, start, end per span
# (docs/evidence/sie-smoke.md, live 2026-12-02; https://superlinked.com/docs/extract/).
LABELS = {
    "symptom": "symptom",
    "time reference": None,
    "scope": "scope",
    "suspected cause": "suspected_cause",
    "action taken": "action_taken",
    "request or instruction": "request",
    "service name": None,
}
MIN_SCORE = 0.5


def _locate(text: str, span: dict[str, Any]) -> tuple[int, int] | None:
    start, end, said = span.get("start"), span.get("end"), str(span.get("text") or "")
    if isinstance(start, int) and isinstance(end, int) and text[start:end] == said:
        return start, end
    found = text.find(said) if said else -1
    return (found, found + len(said)) if found >= 0 else None


def _gliner_unit(unit: TextUnit, result: dict[str, Any]) -> list[Claim]:
    spans = clauses(unit.text)
    grouped: dict[tuple[int, int], dict[str, list[dict[str, Any]]]] = {}
    for span in result.get("entities") or []:
        if float(span.get("score") or 0) < MIN_SCORE or span.get("label") not in LABELS:
            continue
        where = _locate(unit.text, span)
        if where is None:
            continue
        clause = next(((s, e) for s, e in spans if s <= where[0] < e), where)
        grouped.setdefault(clause, {}).setdefault(span["label"], []).append(span)
    out: list[Claim] = []
    for (start, end), labels in sorted(grouped.items()):
        clause = unit.text[start:end]
        service = next(
            (
                found
                for name in labels.get("service name", [])
                if (found := match_service(name["text"])) != (None, None)
            ),
            match_service(clause),
        )
        when = next(
            (
                ref
                for s in labels.get("time reference", [])
                if (ref := normalize(s["text"], unit.ts, unit.tz))
            ),
            normalize(clause, unit.ts, unit.tz),
        )
        kinds = [(LABELS[lab], s) for lab, ss in labels.items() if LABELS[lab] for s in ss]
        if not kinds and labels.get("time reference"):
            kinds = [("time", max(labels["time reference"], key=lambda s: s["score"]))]
        if _REQUEST.search(clause) and not _ACTION.search(clause):
            kinds = [(k, s) for k, s in kinds if k != "action_taken"]  # an ask is not a deed
        seen: set[str] = set()
        for kind, span in sorted(kinds, key=lambda ks: -float(ks[1]["score"])):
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
                    service=service,
                    when=when,
                )
            )
    # The request rules always run: an instruction is flagged whatever the model says.
    for rule in _rules_unit(unit):
        if rule.kind == "request" and not any(
            c.kind == "request" and c.char_start < rule.char_end and rule.char_start < c.char_end
            for c in out
        ):
            out.append(rule)
    return out or [_catch_all(unit, "gliner2")]


def extract_claims(units: list[TextUnit], *, use_sie: bool) -> tuple[list[Claim], str | None]:
    """(claims, fallback reason or None). With SIE on, one GLiNER2 call for the whole thread;
    SIE off or a failed call: the rules, with the reason for the `fallback.human_extract` line."""
    if not units:
        return [], None
    if not use_sie:
        return rules_extract(units), "SIE off (VERDICT_SIE=off, job off or no key)"
    try:
        results = sie.extract("extract", [u.text for u in units], labels=list(LABELS))
    except sie.SieError as exc:
        return rules_extract(units), f"extract failed, rules used: {exc}"[:300]
    out = []
    for unit, result in zip(units, results, strict=True):
        out.extend(_gliner_unit(unit, result if isinstance(result, dict) else {}))
    return out, None
