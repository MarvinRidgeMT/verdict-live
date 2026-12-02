from datetime import UTC, datetime

import pytest

from mcp_read import jaeger, timeutil

AT = datetime(2026, 3, 12, 21, 40, tzinfo=UTC)


def test_frozen_clock_overrides_now_and_restores():
    with timeutil.frozen_clock(AT):
        assert timeutil.now_utc() == AT
        assert jaeger.now_s() == AT.timestamp()
        assert timeutil.age(datetime(2026, 3, 12, 21, 30, tzinfo=UTC)) == "10m"
    assert abs((timeutil.now_utc() - datetime.now(UTC)).total_seconds()) < 5


def test_frozen_clock_restores_after_exception():
    with pytest.raises(RuntimeError), timeutil.frozen_clock(AT):
        raise RuntimeError("boom")
    assert timeutil.now_utc() != AT


def test_frozen_clock_requires_aware_datetime():
    with pytest.raises(ValueError), timeutil.frozen_clock(datetime(2026, 3, 12)):
        pass
