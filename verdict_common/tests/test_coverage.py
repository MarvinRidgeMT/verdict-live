import pytest

from verdict_common.coverage import coverage_text, interval_of, interval_text

IV = {"low": 0.8047, "high": 0.9722, "quantiles": [0.05, 0.95], "n_calibration": 30}


def test_wording_with_an_interval():
    assert coverage_text(0.9, IV) == (
        "target 90%; with 30 calibration cases, actual coverage is likely between 80% and 97%"
    )


def test_target_only_without_an_interval():
    assert coverage_text(0.9) == "target 90%"
    assert coverage_text(0.75, None) == "target 75%"
    assert interval_text(None) is None


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"low": 0.8, "high": 0.97},
        {"low": 0.98, "high": 0.97, "n_calibration": 30},
        {"low": "0.8", "high": 0.97, "n_calibration": 30},
        {"low": 0.8, "high": 0.97, "n_calibration": 0},
        {"low": 0.8, "high": 0.97, "n_calibration": True},
        {"low": -0.1, "high": 0.97, "n_calibration": 30},
        [0.8, 0.97],
    ],
)
def test_malformed_interval_shows_only_the_target(bad):
    assert interval_of(bad) is None
    assert coverage_text(0.9, bad) == "target 90%"


def test_one_case_is_singular():
    assert interval_text({"low": 0.1, "high": 0.9, "n_calibration": 1}).startswith(
        "with 1 calibration case,"
    )
