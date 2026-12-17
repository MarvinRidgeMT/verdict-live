"""conformal_more: finite-sample math, train-only guard, budget refusal, new-path-only fit."""

from __future__ import annotations

import json
import math
from argparse import Namespace
from pathlib import Path

import pytest
from verdict_eval import conformal_more as cm
from verdict_eval.history.guard import HeldOutAccessError

FROZEN = json.loads(cm.FROZEN_CALIBRATION.read_text(encoding="utf-8"))


# --- math ----------------------------------------------------------------------------------


def test_rank_matches_the_frozen_calibration():
    assert (FROZEN["n"], FROZEN["alpha"]) == (38, 0.25)
    assert cm.conformal_rank(38, 0.25) == 30
    row = cm.finite_sample_row(38, 0.25)
    assert row["in_sample_level"] == pytest.approx(30 / 38, abs=1e-4)  # 0.789, the prereg value
    assert row["expected_coverage"] == pytest.approx(30 / 39, abs=1e-4)


@pytest.mark.parametrize("n,rank", [(76, 58), (152, 115), (3, 3), (2, 3)])
def test_rank_values(n, rank):
    assert cm.conformal_rank(n, 0.25) == rank


def test_more_runs_shrink_inflation_and_spread():
    rows = cm.estimate_table(38)
    infl = [r["inflation_pp"] for r in rows]
    sd = [r["coverage_sd"] for r in rows]
    assert infl == sorted(infl, reverse=True) and infl[-1] < 1.0
    assert sd == sorted(sd, reverse=True)
    assert all(r["expected_coverage"] >= 0.75 for r in rows)  # the guarantee holds at every n


def test_beta_helpers_agree():
    assert cm.beta_cdf_int(0.5, 1, 1) == pytest.approx(0.5)
    q = cm.beta_ppf_int(0.3, 30, 9)
    assert cm.beta_cdf_int(q, 30, 9) == pytest.approx(0.3, abs=1e-6)


def test_repeats_count_less_than_new_variants():
    assert cm.effective_n(152, 4, 0.0) == 152
    assert cm.effective_n(152, 4, 1.0) == 38


def test_weighted_quantile_gives_each_variant_one_vote():
    # variant a has 9 easy repeats, b..d one hard run each: pooled would be dominated by a
    scores = [0.0] * 9 + [0.5, 0.6, 0.7]
    groups = ["a"] * 9 + ["b", "c", "d"]
    assert cm.weighted_q_hat(scores, groups, 0.25) == 0.7  # needs 3.75 of 4 variant votes
    scores += [0.1] * 4
    groups += ["e", "f", "g", "h"]
    assert cm.weighted_q_hat(scores, groups, 0.25) == 0.6
    assert sorted(scores)[cm.conformal_rank(len(scores), 0.25) - 1] == 0.1  # pooled: a's repeats
    assert cm.weighted_q_hat([0.1, 0.2], ["a", "b"], 0.25) == math.inf  # 2 variants: too few


# --- train-only guard ------------------------------------------------------------------------


def _variant(path: Path, vid: str, split: str = "train", family: str = "oom") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{vid}.yaml").write_text(f"id: {vid}\nfamily: {family}\nsplit: {split}\n")


def test_real_train_suite_loads_without_touching_heldout(monkeypatch):
    opened: list[str] = []
    real_open = Path.read_text

    def spy(self, *a, **kw):
        opened.append(str(self))
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy)
    variants = cm.load_train_variants()
    assert len(variants) >= 30 and len({v.family for v in variants}) == 10
    assert opened and all("/faults/suite/train/" in p for p in opened)
    assert not any(cm.is_heldout_path(p) or "ground_truth" in p for p in opened)


def test_heldout_suite_dir_is_refused(tmp_path):
    suite = tmp_path / "held-out"
    _variant(suite, "x")
    with pytest.raises(HeldOutAccessError):
        cm.load_train_variants(suite)


def test_non_train_split_is_refused(tmp_path):
    _variant(tmp_path, "a")
    _variant(tmp_path, "b", split="heldout")
    with pytest.raises(HeldOutAccessError):
        cm.load_train_variants(tmp_path)


def test_label_rows_must_be_train(tmp_path):
    f = tmp_path / "labels.json"
    f.write_text(json.dumps({"tier1-gate-run-1": {"split": "heldout", "causes": []}}))
    with pytest.raises(HeldOutAccessError):
        cm.merge_train_labels([f])
    f.write_text(json.dumps({"../x": {"split": "train", "causes": []}}))
    with pytest.raises(HeldOutAccessError):
        cm.merge_train_labels([f])


def test_cli_maps_heldout_to_exit_3(tmp_path, monkeypatch):
    suite = tmp_path / "heldout"
    _variant(suite, "x")
    monkeypatch.setattr(cm, "TRAIN_SUITE", suite)
    rc = cm.main(["plan", "--n", "2", "--out", str(tmp_path / "o"), "--dry-run"])
    assert rc == cm.EXIT_HELDOUT


def test_schedule_is_balanced_over_families():
    vs = [cm.TrainVariant(f"{f}-{i}", f) for f in "abc" for i in range(4 if f != "c" else 2)]
    picks = cm.schedule(vs, 30)
    counts = {f: sum(p.family == f for p in picks) for f in "abc"}
    assert counts == {"a": 10, "b": 10, "c": 10}
    assert cm.schedule(vs, 30) == picks  # seeded


# --- outputs never overwrite frozen files ------------------------------------------------------


@pytest.mark.parametrize(
    "rel", ["evidence/calibration", "evidence/calibration/x", "guard", "faults/x", "a/heldout/b"]
)
def test_protected_outputs_are_refused(rel):
    with pytest.raises((ValueError, HeldOutAccessError)):
        cm.check_out(cm.REPO / rel)


def test_new_calibration_path_refuses_existing(tmp_path):
    (tmp_path / "conformal.json").write_text("{}")
    with pytest.raises(FileExistsError):
        cm.new_calibration_path(tmp_path, "conformal.json")


# --- cost and budget ---------------------------------------------------------------------------


def test_cost_is_from_prices_and_scales_with_n():
    one = cm.cost_estimate(1)
    assert 0 < one["sie_usd_per_run_list"] < 0.01
    big = cm.cost_estimate(100)
    assert big["sie_calls"] == 100 * cm.SIE_CALLS_PER_RUN
    assert big["sie_usd_est"] == pytest.approx(100 * one["sie_usd_est"], rel=1e-3)


def test_measured_cost_wins_when_higher(tmp_path):
    run = tmp_path / "tier1-gate-run-1"
    run.mkdir()
    lines = [{"component": "sie.rerank", "cost_usd": 0.5}, {"component": "sie.mock"}]
    (run / "runlog.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    m = cm.measured_sie_per_run(tmp_path)
    assert m == {"runs": 1, "calls": 1, "usd": 0.5}
    assert cm.cost_estimate(2, measured=m, safety=1)["sie_usd_est"] == 1.0


def test_dry_run_refuses_past_sie_max_usd(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SIE_MAX_USD", "0.001")
    monkeypatch.setattr(cm, "sie_ledger_total", lambda: 0.0)
    rc = cm.main(["plan", "--n", "50", "--out", str(tmp_path / "o"), "--dry-run"])
    assert rc == cm.EXIT_BUDGET
    assert not (tmp_path / "o").exists()
    doc = json.loads(capsys.readouterr().out)
    assert doc["sie_usd_est"] > 0.001 and doc["dry_run"] is True
    assert "variants" in doc and all(isinstance(k, str) for k in doc["families"])


def test_dry_run_writes_nothing_and_prints_no_variant_ids(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SIE_MAX_USD", "100")
    monkeypatch.setattr(cm, "sie_ledger_total", lambda: 0.0)
    assert cm.main(["plan", "--n", "10", "--out", str(tmp_path / "o"), "--dry-run"]) == 0
    assert not (tmp_path / "o").exists()
    out = capsys.readouterr().out
    assert not any(v.variant_id in out for v in cm.load_train_variants())


def _planned(tmp_path, monkeypatch, n=3):
    monkeypatch.setenv("SIE_MAX_USD", "100")
    monkeypatch.setattr(cm, "sie_ledger_total", lambda: 0.0)
    out = tmp_path / "o"
    assert cm.main(["plan", "--n", str(n), "--out", str(out)]) == 0
    return out


def test_run_stops_at_the_ledger_cap(tmp_path, monkeypatch):
    out = _planned(tmp_path, monkeypatch)
    spent = iter([0.0, 99.99999, 99.99999])
    monkeypatch.setattr(cm, "sie_ledger_total", lambda: next(spent))
    calls = []
    args = Namespace(out=str(out), runs=str(tmp_path / "runs"), watch=None, cooldown=0.0)
    rc = cm.cmd_run(args, run_one=lambda v, *a: calls.append(v) or 0, sleep=lambda s: None)
    assert rc == cm.EXIT_BUDGET and len(calls) == 1
    # resumes after the first run
    monkeypatch.setattr(cm, "sie_ledger_total", lambda: 0.0)
    rc = cm.cmd_run(args, run_one=lambda v, *a: calls.append(v) or 0, sleep=lambda s: None)
    assert rc == 0 and len(calls) == 3


def test_run_refuses_sie_off(tmp_path, monkeypatch):
    out = _planned(tmp_path, monkeypatch)
    monkeypatch.setenv("VERDICT_SIE", "off")
    args = Namespace(out=str(out), runs=str(tmp_path), watch=None, cooldown=0.0)
    assert cm.cmd_run(args, run_one=lambda *a: 0, sleep=lambda s: None) == cm.EXIT_USAGE


# --- fit: pooled, into the new path only ------------------------------------------------------


def _fake_runs(root: Path, labels: Path, n: int, prefix: str) -> None:
    rows = {}
    for i in range(n):
        name = f"tier1-gate-{prefix}{i}"
        (root / name).mkdir(parents=True)
        true = f"memory_limit_too_low@Deployment/boutique/svc{i % 5}"
        other = f"injected_latency@Deployment/boutique/svc{(i + 1) % 5}"
        p = 0.4 + 0.6 * ((i * 7) % 10) / 10
        (root / name / "tier1_probs.json").write_text(
            json.dumps({"probs": {true: p, other: 1 - p}})
        )
        rows[name] = {
            "split": "train",
            "variant": f"v{i % 13}",
            "causes": [{"cause_label": true.split("@")[0], "target": true.split("@")[1]}],
        }
    labels.write_text(json.dumps(rows))


def test_fit_pools_and_never_touches_the_frozen_file(tmp_path):
    frozen_before = cm.FROZEN_CALIBRATION.read_bytes()
    old_runs, old_labels = tmp_path / "old", tmp_path / "old-labels.json"
    _fake_runs(old_runs, old_labels, 20, "a")
    out, new_runs = tmp_path / "out", tmp_path / "runs"
    (out / cm.GATE_DIR).mkdir(parents=True)
    _fake_runs(new_runs, out / cm.GATE_DIR / "tier1-gate-labels.json", 20, "b")
    rc = cm.main(
        ["fit", "--out", str(out), "--runs", str(new_runs), "--existing-runs", str(old_runs),
         "--existing-labels", str(old_labels), "--b", "20"]
    )  # fmt: skip
    assert rc == 0
    rep = json.loads((out / "fit-report.json").read_text())
    assert rep["examples"] == 40
    for name in ("conformal.json", "conformal-variant-weighted.json"):
        cal = json.loads((out / name).read_text())
        assert cal["score_source"] == "tier1" and cal["alpha"] == 0.25 and cal["n"] == 40
        assert (out / f"{name}.sha256").is_file()
    assert cm.FROZEN_CALIBRATION.read_bytes() == frozen_before
    # a second fit into the same out refuses rather than overwriting
    with pytest.raises(FileExistsError):
        cm.main(["fit", "--out", str(out), "--runs", str(new_runs)])


def test_bootstrap_reports_tighter_q_hat_with_more_runs(tmp_path):
    from evidence import conformal

    ex = [
        conformal.Example({"a": 0.3 + 0.7 * (i % 10) / 10, "b": 0.2}, frozenset({"a"}), f"v{i % 9}")
        for i in range(36)
    ]
    rows = cm.bootstrap(ex, sizes=[36, 144], b=200)
    w = [r["q_hat"]["p95"] - r["q_hat"]["p05"] for r in rows]
    assert w[1] <= w[0]


def test_estimate_bootstrap_leaves_the_source_runs_untouched(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cm, "OUT_ROOT", tmp_path / "cache")
    runs, labels = tmp_path / "frozen", tmp_path / "labels.json"
    _fake_runs(runs, labels, 20, "a")
    before = sorted(p.name for p in runs.iterdir())
    rc = cm.main(["estimate", "--runs", str(runs), "--labels", str(labels), "--b", "20"])
    assert rc == 0 and sorted(p.name for p in runs.iterdir()) == before
    doc = json.loads(capsys.readouterr().out)
    assert doc["pool"] == 20 and [r["n"] for r in doc["bootstrap"]] == [20, 40, 80]
