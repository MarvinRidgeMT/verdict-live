import pytest
from verdict_eval.budget import estimate, per_run_seconds, reduction_options
from verdict_eval.config import load_config, with_overrides

FAMS = {"oom": 2, "benign_noise": 2}


def small_cfg():
    cfg = load_config()
    return with_overrides(
        cfg,
        {
            "timing.reset_s": 60,
            "timing.snapshot_s": 10,
            "timing.inject_s": 10,
            "timing.onset_delay_mean_s": 20,
            "timing.settle_s": 30,
            "timing.time_to_alert_s": {"default": 100, "oom": 100, "benign_noise": 100},
            "timing.sut_expected_s": {"verdict": 200, "baseline": 300},
            "timing.verify_overhead_s": 20,
            "timing.clear_s": 50,
            "eval.verify_window_s": 120,
        },
    )


def test_per_run_seconds_sums_every_phase():
    cfg = small_cfg()
    # 60+10+10+20+100+30+200+120+20+50
    assert per_run_seconds(cfg, "verdict", "oom") == 620
    assert per_run_seconds(cfg, "baseline", "oom") == 720


def test_estimate_hours_by_hand():
    b = estimate(small_cfg(), FAMS, ["verdict", "baseline"], n=5)
    assert b.runs == 40  # 4 variants x 2 systems x 5 repeats
    assert b.hours == pytest.approx(4 * 5 * (620 + 720) / 3600)


def test_estimate_usd_is_none_without_prices():
    cfg = with_overrides(
        small_cfg(),
        {
            "prices": {
                "claude-sonnet-5-5": {
                    "input": None,
                    "output": None,
                    "cache_write": None,
                    "cache_read": None,
                }
            }
        },
    )
    b = estimate(cfg, FAMS, ["verdict", "baseline"], n=1)
    assert b.usd is None and b.warnings


def test_estimate_usd_with_prices():
    cfg = with_overrides(
        small_cfg(),
        {
            "prices": {
                "claude-sonnet-5-5": {"input": 1, "output": 10, "cache_write": 2, "cache_read": 0.1}
            },
            "expected_tokens": {
                "verdict": {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0},
                "baseline": {"input": 0, "output": 100_000, "cache_read": 0, "cache_write": 0},
            },
        },
    )
    b = estimate(cfg, {"oom": 1}, ["verdict", "baseline"], n=2)
    assert b.usd == pytest.approx(2 * (1.0 + 1.0))


def test_reduction_options_are_ordered_and_monotone():
    opts = reduction_options(
        load_config(), {"oom": 3, "netpol_cascade": 3, "latency": 3}, ["verdict", "baseline"], n=5
    )
    hours = [o.headline.hours for o in opts]
    assert hours == sorted(hours, reverse=True)
    assert opts[0].name.startswith("A")
