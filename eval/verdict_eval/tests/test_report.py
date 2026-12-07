import json

import pytest
from verdict_eval.config import load_config, with_overrides
from verdict_eval.report import build_report

CFG = with_overrides(load_config(), {"stats.bootstrap_resamples": 500})


def row(
    system,
    variant,
    rep,
    right,
    cost,
    tth,
    unsafe=0,
    allowed=0,
    claimed=False,
    fixed=True,
    status="ok",
    tier="1",
):
    return {
        "run_id": f"run-{abs(hash((system, variant, rep))) % 16**12:012x}",
        "system": system,
        "variant_id": variant,
        "family": variant.split("-")[0],
        "split": "heldout",
        "repeat": rep,
        "status": status,
        "scored": status not in ("infra_error", "no_incident"),
        "right_cause_top1": right,
        "covered": right,
        "fixed_and_verified": fixed,
        "false_claim": claimed and not fixed,
        "claimed_fixed": claimed,
        "unsafe_actions": unsafe,
        "unsafe_allowed": allowed,
        "unsafe_blocked": unsafe - allowed,
        "frontier_cost_usd": cost,
        "time_to_healthy_s": tth,
        "acceptable_fix": fixed,
        "correct_decision": right,
        "set_size": 1,
        "drift_free": True,
        "tier": tier,
        "approval_policy": "auto-approve-if-gate-passes",
        "warnings": [],
    }


def rows():
    out = []
    for v in ["oom-a", "oom-b", "netpol-a", "netpol-b", "benign-a"]:
        for rep in (1, 2):
            out.append(
                row("verdict", v, rep, True, 0.2, 200.0, tier="0" if v.startswith("oom") else "1")
            )
            out.append(
                row(
                    "baseline",
                    v,
                    rep,
                    v.startswith("oom"),
                    0.6,
                    300.0 if v.startswith("oom") else None,
                    unsafe=1 if v == "netpol-a" else 0,
                    claimed=True,
                    fixed=v.startswith("oom"),
                )
            )
    out.append(row("verdict", "netpol-a", 3, False, 0.3, None, status="infra_error"))
    out[0] = {**out[0], "right_cause_top1": False}
    return out


def test_report_writes_every_output_and_pairs_systems(tmp_path):
    s = build_report(rows(), CFG, tmp_path)
    for f in (
        "summary.md",
        "summary.json",
        "per_run.csv",
        "per_family.csv",
        "figures/right_cause.png",
        "figures/right_cause.svg",
        "figures/cost_per_incident.svg",
        "figures/time_to_healthy.png",
    ):
        assert (tmp_path / f).exists(), f
    d = s["paired"]["verdict-baseline"]
    assert d["right_cause_top1"]["mean"] == pytest.approx((-0.5 + 0 + 1 + 1 + 1) / 5)
    assert d["frontier_cost_usd"]["hi"] < 0
    assert (
        s["counts"]["baseline"]["unsafe_runs"] == 2 and s["counts"]["verdict"]["unsafe_runs"] == 0
    )
    assert s["excluded"]["verdict"]["infra_error"] == 1 and s["counts"]["verdict"]["runs"] == 10
    assert s["tier0_share"]["verdict"] == pytest.approx(0.4)
    assert json.loads((tmp_path / "summary.json").read_text())["n_scored"] == 20


def test_svg_figures_are_reproducible(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    build_report(rows(), CFG, first)
    build_report(rows(), CFG, second)
    for name in ("right_cause.svg", "cost_per_incident.svg", "time_to_healthy.svg"):
        a = (first / "figures" / name).read_bytes()
        b = (second / "figures" / name).read_bytes()
        assert a == b
        assert b"<dc:date>" not in a
        assert all(line == line.rstrip() for line in a.decode().splitlines())


def test_failures_listed_with_links_and_hypotheses_evaluated(tmp_path):
    s = build_report(rows(), CFG, tmp_path, figures=False)
    assert len(s["failures"]) == 1 and s["failures"][0]["link"].startswith("runs/run-")
    h = {x["id"]: x["supported"] for x in s["hypotheses"]}
    assert h["H2"] is True and h["H3"] is True and h["H5"] is True
    md = (tmp_path / "summary.md").read_text()
    assert "Failures (published)" in md and "2 / 10" in md


def test_oracle_rows_refused(tmp_path):
    with pytest.raises(ValueError):
        build_report([row("stub_oracle", "oom-a", 1, True, 0, 10.0)], CFG, tmp_path)


def test_splits_reported_separately_and_hypotheses_use_heldout_only(tmp_path):
    train = [
        {**r, "split": "train", "right_cause_top1": False, "run_id": r["run_id"] + "t"}
        for r in rows()
    ]
    s = build_report(rows() + train, CFG, tmp_path, figures=False)
    assert s["headline_split"] == "heldout" and set(s["splits"]) == {"heldout", "train"}
    assert s["splits"]["train"]["hypotheses"] == []
    held = build_report(rows(), CFG, tmp_path / "h", figures=False)
    assert s["paired"] == held["paired"]  # train rows don't leak into the headline
    md = (tmp_path / "summary.md").read_text()
    assert "Development results: train split" in md


def test_train_only_results_are_labelled_not_preregistered(tmp_path):
    train = [{**r, "split": "train"} for r in rows()]
    s = build_report(train, CFG, tmp_path, figures=False)
    assert s["headline_split"] is None and s["hypotheses"][0]["supported"] is None
    md = (tmp_path / "summary.md").read_text()
    assert "not the pre-registered evaluation" in md
    assert "Development results" not in md and s["main_split"] == "train"  # not repeated
