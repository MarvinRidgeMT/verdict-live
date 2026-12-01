"""Voice note -> transcript.json; screenshot -> screenshot_<n>.json (VQA + caption + OCR)."""

import json
from pathlib import Path

from evidence.human.screenshot import QUESTIONS, ocr_agreement, read_screenshot
from evidence.human.sie import FLORENCE_CAPTION, FLORENCE_VQA, OCR, WHISPER, SieGateway
from evidence.human.transcribe import transcribe

INC = "inc-0123456789ab"


def _gw(tmp_path: Path, serverless=None, local=None) -> SieGateway:
    return SieGateway(
        serverless=serverless,
        local=local,
        cache_dir=tmp_path / "cache",
        runlog=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        incident_id=INC,
    )


def _entry(name: str, sha: str = "a" * 64) -> dict:
    return {"name": name, "sha256": sha, "recorded_at": "2026-12-01T19:20:00Z", "tz": None}


def test_transcript_segments_mapped(tmp_path, fake_sie) -> None:
    def respond(model, item, kw):
        assert model == WHISPER
        assert item["audio"]["format"] == "m4a"
        assert kw["options"] == {"timestamp_granularities": ["segment"]}
        return {
            "data": {
                "text": "Payment is down. I restarted checkout.",
                "language": "english",
                "duration_ms": 6400,
                "segments": [
                    {"id": 0, "start": 0.0, "end": 2.4, "text": " Payment is down."},
                    {"id": 1, "start": 2.4, "end": 6.4, "text": " I restarted checkout."},
                ],
            },
            "request": {"id": "r1", "usage": {"audio_ms": 6400}},
        }

    audio = tmp_path / "note.m4a"
    audio.write_bytes(b"fake-audio")
    out = transcribe(
        _gw(tmp_path, serverless=fake_sie(respond)), audio, _entry("note.m4a"), tmp_path
    )
    assert out["segments"] == [
        {"start_s": 0.0, "end_s": 2.4, "text": "Payment is down."},
        {"start_s": 2.4, "end_s": 6.4, "text": "I restarted checkout."},
    ]
    assert out["duration_s"] == 6.4 and out["language"] == "english"
    assert out["evidence_id"].startswith("ev-")
    saved = json.loads((tmp_path / "transcript_note.json").read_text())
    assert saved == out


def test_transcript_without_segments_falls_back_to_one(tmp_path, fake_sie) -> None:
    sie = fake_sie(lambda m, i, k: {"data": {"text": "all good", "duration_ms": 2000}})
    audio = tmp_path / "n.wav"
    audio.write_bytes(b"x")
    out = transcribe(_gw(tmp_path, serverless=sie), audio, _entry("n.wav"), tmp_path)
    assert out["segments"] == [{"start_s": 0.0, "end_s": 2.0, "text": "all good"}]


def _screenshot_respond(model, item, kw):
    if model == FLORENCE_VQA:
        answers = {
            QUESTIONS["panel"]: "checkoutservice error ratio",
            QUESTIONS["spike_time"]: "14:12",
            QUESTIONS["value_or_error"]: "",
        }
        return {"entities": [{"text": answers[kw["instruction"]], "label": "answer", "score": 1.0}]}
    if model == FLORENCE_CAPTION:
        return {"entities": [{"text": "A line graph on a dark page", "label": "caption"}]}
    if model == OCR:
        return {
            "entities": [{"text": "Prometheus\ncheckoutservice error ratio\n14:10 14:12 14:14"}],
            "request": {"id": "r9", "usage": {"images": 1}},
        }
    raise AssertionError(model)


def test_screenshot_fields_and_ocr_agreement(tmp_path, fake_sie) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"png")
    sie = fake_sie(_screenshot_respond)
    out = read_screenshot(
        _gw(tmp_path, serverless=sie, local=sie), img, _entry("shot.png"), 1, tmp_path
    )
    assert out["fields"]["panel"]["answer"] == "checkoutservice error ratio"
    assert out["fields"]["panel"]["confidence"] == 0.9
    assert out["fields"]["panel"]["confidence_method"] == "ocr_agreement"
    assert out["fields"]["spike_time"]["confidence"] == 0.9
    assert out["caption"] == "A line graph on a dark page"
    assert "checkoutservice" in out["ocr_text"]
    assert len(out["evidence_ids"]) == 5  # 3 questions + caption + OCR
    assert json.loads((tmp_path / "screenshot_1.json").read_text()) == out
    vqa_calls = [c for c in sie.calls if c[0] == FLORENCE_VQA]
    assert all(c[2]["options"] == {"task": "<DocVQA>"} for c in vqa_calls)


def test_empty_answer_zero_confidence(tmp_path, fake_sie) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"png")
    sie = fake_sie(_screenshot_respond)
    out = read_screenshot(
        _gw(tmp_path, serverless=sie, local=sie), img, _entry("shot.png"), 1, tmp_path
    )
    assert out["fields"]["value_or_error"] == {
        "answer": "",
        "confidence": 0.0,
        "confidence_method": "ocr_agreement",
        "evidence_id": out["fields"]["value_or_error"]["evidence_id"],
        "error": None,
    }


def test_local_server_down_still_writes_fields_with_error(tmp_path, fake_sie) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"png")
    serverless = fake_sie(_screenshot_respond)
    out = read_screenshot(
        _gw(tmp_path, serverless=serverless), img, _entry("shot.png"), 2, tmp_path
    )
    panel = out["fields"]["panel"]
    assert panel["answer"] == "" and panel["confidence"] == 0.0
    assert "SIE_LOCAL_URL" in panel["error"]
    assert out["ocr_text"].startswith("Prometheus")  # OCR (serverless) still ran


def test_ocr_failure_still_writes_fields_with_low_confidence(tmp_path, fake_sie) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"png")
    local = fake_sie(_screenshot_respond)
    out = read_screenshot(_gw(tmp_path, local=local), img, _entry("shot.png"), 3, tmp_path)
    assert out["ocr_text"] == "" and "SIE_API_KEY" in out["ocr_error"]
    assert out["fields"]["panel"]["confidence"] == 0.3


def test_ocr_agreement_levels() -> None:
    ocr = "Prometheus checkoutservice 14:10 errors"
    assert ocr_agreement("checkoutservice 14:10", ocr) == 0.9
    assert ocr_agreement("checkoutservice payment", ocr) == 0.6
    assert ocr_agreement("cart", ocr) == 0.3
    assert ocr_agreement("", ocr) == 0.0
