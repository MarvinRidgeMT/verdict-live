"""GLiNER2 (SIE labels mode) spans -> typed claims with exact offsets."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from evidence.human.claims import LABELS, TextUnit, gliner_extract
from evidence.human.sie import GLINER, SieGateway

NY = ZoneInfo("America/New_York")
TS = datetime(2026, 12, 1, 19, 20, tzinfo=UTC)


def _gw(tmp_path: Path, sie) -> SieGateway:
    return SieGateway(
        serverless=sie,
        local=None,
        cache_dir=tmp_path / "cache",
        runlog=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
    )


def _span(text: str, sub: str, label: str, score: float = 0.9) -> dict:
    start = text.index(sub)
    return {"text": sub, "label": label, "score": score, "start": start, "end": start + len(sub)}


def _respond(spans_for):
    def respond(model, item, kw):
        assert model == GLINER and kw["labels"] == LABELS
        return {"entities": spans_for(item["text"]), "request": {"usage": {"input_tokens": 20}}}

    return respond


def _unit(text: str, ev: tuple[str, ...] = ()) -> TextUnit:
    return TextUnit(
        text=text, file="note.m4a", ts=TS, tz=NY, locator={"segment": 0}, evidence_ids=ev
    )


def test_gliner_spans_become_claims_with_offsets(tmp_path, fake_sie) -> None:
    text = "Hey, payment is down. I restarted the cart pod"

    def spans(t):
        return [
            _span(t, "payment", "service name"),
            _span(t, "payment is down", "symptom", 0.82),
            _span(t, "restarted the cart pod", "action taken", 0.77),
        ]

    unit = _unit(text, ev=("ev-aaaaaaaaaaaa",))
    claims = gliner_extract(_gw(tmp_path, fake_sie(_respond(spans))), [unit])
    assert [c.kind for c in claims] == ["symptom", "action_taken"]
    symptom, action = claims
    assert symptom.service == "paymentservice" and symptom.confidence == 0.82
    assert symptom.extractor == "gliner2"
    assert action.service == "cartservice"
    for claim in claims:
        loc = claim.source["offset_or_segment"]
        assert text[loc["char_start"] : loc["char_end"]] == claim.quote
        assert loc["segment"] == 0
        assert claim.evidence_ids[0] == "ev-aaaaaaaaaaaa"
        assert claim.evidence_ids[1].startswith("ev-")  # the sie.extract call


def test_time_span_attached_to_symptom(tmp_path, fake_sie) -> None:
    text = "checkout errors since about 2"

    def spans(t):
        return [_span(t, "checkout errors", "symptom"), _span(t, "since about 2", "time reference")]

    [claim] = gliner_extract(_gw(tmp_path, fake_sie(_respond(spans))), [_unit(text)])
    assert claim.time_start == "2026-12-01T19:00:00Z"
    assert claim.metric == "error_rate"


def test_time_only_unit_gives_time_claim(tmp_path, fake_sie) -> None:
    text = "started around 2:10pm"

    def spans(t):
        return [_span(t, "around 2:10pm", "time reference")]

    [claim] = gliner_extract(_gw(tmp_path, fake_sie(_respond(spans))), [_unit(text)])
    assert claim.kind == "time" and claim.time_start == "2026-12-01T19:10:00Z"


def test_low_score_spans_dropped(tmp_path, fake_sie) -> None:
    text = "payment is down"

    def spans(t):
        return [_span(t, "payment is down", "symptom", 0.31)]

    assert gliner_extract(_gw(tmp_path, fake_sie(_respond(spans))), [_unit(text)]) == []


def test_span_without_offsets_is_located(tmp_path, fake_sie) -> None:
    text = "the CDN is broken"

    def spans(_t):
        return [{"text": "CDN is broken", "label": "symptom", "score": 0.9}]

    [claim] = gliner_extract(_gw(tmp_path, fake_sie(_respond(spans))), [_unit(text)])
    assert claim.service is None and claim.service_text == "CDN"


def test_extract_failure_falls_back_to_rules_for_that_unit(
    tmp_path, fake_sie, failing_respond
) -> None:
    [claim] = gliner_extract(_gw(tmp_path, fake_sie(failing_respond)), [_unit("payment is down")])
    assert claim.extractor == "rules" and claim.kind == "symptom"
