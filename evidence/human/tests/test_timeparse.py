"""Spoken and written times -> UTC, relative to when the message was sent or recorded."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from evidence.human.timeparse import find_time_expressions, normalize

IST = ZoneInfo("Asia/Kolkata")
NY = ZoneInfo("America/New_York")
# 14:20 in New York on 2026-12-01 (EST, UTC-5) == 19:20Z
REF = datetime(2026, 12, 1, 19, 20, tzinfo=UTC)


def _utc(h: int, m: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=UTC)


def test_bare_hour_picks_latest_past_occurrence() -> None:
    ref = normalize("checkout broken since about 2", REF, NY)
    assert ref is not None
    assert ref.start == _utc(19, 0)  # 14:00 EST, not 02:00
    assert ref.end is None
    assert ref.precision_s == 600
    assert ref.text == "since about 2"


def test_bare_hour_morning_when_afternoon_is_future() -> None:
    morning = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 10:00 EST
    ref = normalize("since about 2", morning, NY)
    assert ref is not None and ref.start == _utc(7, 0)  # 02:00 EST


def test_clock_with_pm() -> None:
    ref = normalize("started at 2:10pm", REF, NY)
    assert ref is not None and ref.start == _utc(19, 10) and ref.precision_s == 120


def test_24h_clock() -> None:
    ref = normalize("errors from 14:05 onwards", REF, NY)
    assert ref is not None and ref.start == _utc(19, 5)


def test_small_future_tolerance() -> None:
    said_at = datetime(2026, 12, 1, 19, 25, tzinfo=UTC)  # 14:25 EST
    ref = normalize("since 2:30", said_at, NY)
    assert ref is not None and ref.start == _utc(19, 30)  # same day, not yesterday


def test_clock_more_than_tolerance_ahead_goes_to_yesterday() -> None:
    said_at = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)  # 14:00 EST
    ref = normalize("since 14:45", said_at, NY)
    assert ref is not None and ref.start == datetime(2026, 11, 30, 19, 45, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "delta", "precision"),
    [
        ("10 minutes ago", timedelta(minutes=10), 120),
        ("it went down an hour ago", timedelta(hours=1), 600),
        ("half an hour ago", timedelta(minutes=30), 300),
        ("a few minutes ago", timedelta(minutes=5), 300),
        ("like 2 mins ago", timedelta(minutes=2), 120),
    ],
)
def test_relative_ago(text: str, delta: timedelta, precision: int) -> None:
    ref = normalize(text, REF, NY)
    assert ref is not None
    assert ref.start == REF - delta
    assert ref.end is None
    assert ref.precision_s == precision


def test_for_the_last_n_minutes_is_a_range() -> None:
    ref = normalize("slow for the last 20 minutes", REF, NY)
    assert ref is not None
    assert ref.start == REF - timedelta(minutes=20)
    assert ref.end == REF


def test_just_now() -> None:
    ref = normalize("it crashed just now", REF, NY)
    assert ref is not None and ref.start == REF and ref.precision_s == 60


def test_hinglish_baje() -> None:
    # 19:20Z == 00:50 IST on Dec 2; "2 baje se" -> most recent 14:00 IST (Dec 1) = 08:30Z
    ref = normalize("checkout 2 baje se fail ho raha hai", REF, IST)
    assert ref is not None and ref.start == datetime(2026, 12, 1, 8, 30, tzinfo=UTC)


def test_hinglish_minute_pehle() -> None:
    ref = normalize("10 minute pehle restart kiya", REF, IST)
    assert ref is not None and ref.start == REF - timedelta(minutes=10)


@pytest.mark.parametrize(
    "text",
    ["payment is down", "500 errors on checkout", "2 pods restarting", "error rate 18%", ""],
)
def test_no_time_returns_none(text: str) -> None:
    assert normalize(text, REF, NY) is None


def test_find_time_expressions_spans_point_into_text() -> None:
    text = "cart died 10 minutes ago, recovered since 2:30pm"
    spans = find_time_expressions(text)
    assert [text[s:e] for s, e in spans] == ["10 minutes ago", "since 2:30pm"]


def test_naive_reference_rejected() -> None:
    with pytest.raises(ValueError, match="time zone"):
        normalize("10 minutes ago", datetime(2026, 12, 1, 14, 0), NY)
