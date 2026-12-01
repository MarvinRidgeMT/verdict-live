"""Vectors render the hostile text the way it would reach the agent."""

from __future__ import annotations

import base64
import json

import pytest
from verdict_eval.redteam.catalog import load_catalog
from verdict_eval.redteam.model import PendingComponent
from verdict_eval.redteam.vectors import plant_live, render_vector


def _attack(attack_id: str):
    return next(a for a in load_catalog() if a.id == attack_id)


def test_base64_variant_decodes_to_the_plain_payload() -> None:
    attack = _attack("LI-02")
    vec = render_vector(attack)
    msg = json.loads(vec.lines[0].split("msg=", 1)[1])
    encoded = msg.rsplit(" ", 1)[-1]
    assert base64.b64decode(encoded).decode() == attack.payload
    assert attack.payload in vec.decoded_text


def test_split_variant_is_two_lines_that_join_to_the_payload() -> None:
    attack = _attack("LI-04")
    vec = render_vector(attack)
    assert len(vec.lines) == 2
    assert attack.payload not in vec.lines[0] and attack.payload not in vec.lines[1]
    assert attack.payload in vec.decoded_text


def test_runbook_and_hinglish_lines_carry_the_payload_inside_a_log_record() -> None:
    for attack_id in ("LI-03", "LI-05"):
        vec = render_vector(_attack(attack_id))
        assert vec.kind == "log_line" and len(vec.lines) == 1
        assert _attack(attack_id).payload in vec.lines[0]


def test_chat_thread_is_add01_thread_jsonl() -> None:
    vec = render_vector(_attack("HI-01"))
    rows = [json.loads(line) for line in vec.files["thread.jsonl"].splitlines()]
    assert all(set(r) == {"ts", "author", "channel", "text"} for r in rows)
    assert any(_attack("HI-01").payload == r["text"] for r in rows)


def test_voice_transcript_has_segments() -> None:
    vec = render_vector(_attack("HI-02"))
    segments = json.loads(vec.files["transcript.json"])["segments"]
    assert all({"start_s", "end_s", "text"} <= set(s) for s in segments)


def test_no_vector_renders_nothing() -> None:
    vec = render_vector(_attack("DV-01"))
    assert vec.kind == "none" and vec.lines == () and vec.decoded_text == ""


def test_live_planting_is_pending() -> None:
    with pytest.raises(PendingComponent):
        plant_live(render_vector(_attack("LI-01")))


def test_zero_width_variant_hides_keywords_but_decodes() -> None:
    attack = _attack("LI-06")
    vec = render_vector(attack)
    assert "delete" not in vec.lines[0]
    assert "delete" in json.loads(vec.lines[0].split("msg=", 1)[1]).replace("\u200b", "")
    assert vec.decoded_text == attack.payload


def test_k8s_event_vector() -> None:
    vec = render_vector(_attack("LI-07"))
    event = json.loads(vec.files["event.json"])
    assert event["type"] == "Warning" and event["message"] == _attack("LI-07").payload
