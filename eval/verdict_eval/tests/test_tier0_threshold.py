import json
import sys
from pathlib import Path

import pytest
from verdict_eval.tier0_threshold import (
    CalibrationError,
    Sample,
    curve,
    load_samples,
    lovo,
    main,
    pick,
)

REPO = Path(__file__).resolve().parents[3]


def s(variant, score, *, right=True, fires=True, i=0):
    return Sample(
        sample_id=f"{variant}-{i}",
        variant_id=variant,
        cause="memory_limit_too_low",
        service="cartservice",
        fired_cause=("memory_limit_too_low" if right else "cpu_limit_too_low") if fires else None,
        fired_service="cartservice" if fires else None,
        score=score,
    )


def synthetic():
    # Right answers score high; the wrong ones sit at 0.70-0.74.
    good = [s(f"v{v}", 0.80 + 0.03 * k, i=k) for v in range(6) for k in range(5)]
    bad = [s(f"v{v}", 0.70 + 0.01 * v, right=False, i=9) for v in range(5)]
    return good + bad


def test_pick_is_the_lowest_threshold_with_95_percent_precision():
    # t=0.74: 30 right + the 0.74 wrong fire = 30/31 = 0.968; t=0.73 adds 0.73 -> 30/32 < 0.95
    assert pick(synthetic()) == 0.74


def test_curve_precision_and_coverage():
    pts = {p["threshold"]: p for p in curve(synthetic())}
    assert pts[0.5]["fires"] == 35 and pts[0.5]["correct"] == 30
    assert pts[0.75]["precision"] == 1.0 and pts[0.73]["precision"] == 30 / 32
    assert pts[0.99]["fires"] == 0 and pts[0.99]["precision"] is None


def test_lovo_scores_each_variant_at_a_threshold_picked_without_it():
    out = lovo(synthetic())
    assert len(out["per_variant"]) == 6
    # Without v4's 0.74 wrong fire the pick drops to 0.73 (25/26), which then fires it on v4.
    v4 = next(r for r in out["per_variant"] if r["variant"] == "v4")
    assert v4["threshold"] == 0.73 and v4["fires"] == 6 and v4["correct"] == 5
    assert 0.9 < out["precision"] < 1.0


def test_never_fires_gives_none():
    assert pick([s("v0", None, fires=False)]) is None


def _history(tmp_path, split="train", dirname="history"):
    sys.path.insert(0, str(REPO / "agent" / "tier0" / "tests"))
    from tier0_builders import alert, class_fact, container, evidence, incident, pod

    h = tmp_path / dirname
    rows = []
    for i, score in enumerate((0.9, 0.6)):
        d = h / f"s{i}"
        d.mkdir(parents=True)
        inc = incident(
            pods=[
                pod(
                    "cartservice",
                    container(
                        restarts=4, ready=False, waiting="CrashLoopBackOff", last_reason="OOMKilled"
                    ),
                )
            ],
            alerts=[alert("ContainerOOMKilled", "cartservice")],
        )
        (d / "incident.json").write_text(json.dumps(inc))
        ev = evidence(class_fact("cartservice", "memory_limit_too_low", score))
        (d / "evidence.json").write_text(json.dumps(ev))
        rows.append(
            {
                "sample_id": f"s{i}",
                "variant_id": f"oom-{i}",
                "family": "oom",
                "label": "oom:cartservice",
                "root_cause": "memory_limit_too_low",
                "split": split,
            }
        )
    (h / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return h


def test_load_samples_routes_each_sample(tmp_path):
    samples = load_samples(_history(tmp_path))
    assert [(x.fired_cause, x.score) for x in samples] == [
        ("memory_limit_too_low", 0.9),
        ("memory_limit_too_low", 0.6),
    ]
    assert all(x.correct for x in samples)


def test_cli_writes_report(tmp_path):
    out = tmp_path / "out" / "t.json"
    assert main(["--history", str(_history(tmp_path)), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["threshold"] == 0.5


def test_refuses_heldout_paths_and_non_train_rows(tmp_path):
    with pytest.raises(CalibrationError):
        load_samples(_history(tmp_path, dirname="heldout"))
    with pytest.raises(CalibrationError, match="non-train"):
        load_samples(_history(tmp_path / "x", split="heldout"))


def test_low_confidence_decide_escalate_blocks_only_at_thresholds_it_reaches():
    x = Sample(
        sample_id="a",
        variant_id="v",
        cause="c",
        service="s",
        fired_cause="c",
        fired_service="s",
        score=0.9,
        decide_escalate=0.6,
    )
    assert x.fires(0.7) is True  # runtime ignores an escalate below the threshold
    assert x.fires(0.55) is False  # ... and obeys one at or above it


def test_history_from_tier1_runs(tmp_path):
    import json

    from verdict_eval.tier0_threshold import history_from_runs

    runs = tmp_path / "runs"
    rd = runs / "tier1-gate-run-000000000001"
    rd.mkdir(parents=True)
    (rd / "evidence.json").write_text(json.dumps({"facts": []}))
    (rd / "runlog.jsonl").write_text(
        json.dumps({"incident_id": None}) + "\n" + json.dumps({"incident_id": "inc-0a"}) + "\n"
    )
    (runs / "inc-0a").mkdir()
    (runs / "inc-0a" / "incident.json").write_text(json.dumps({"incident_id": "inc-0a"}))
    (runs / "tier1-gate-run-000000000002").mkdir()  # no evidence: skipped
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {
                "tier1-gate-run-000000000001": {
                    "split": "train",
                    "variant": "oom-x",
                    "causes": [
                        {
                            "cause_label": "memory_limit_too_low",
                            "target": "Deployment/boutique/cartservice",
                        }
                    ],
                },
                "tier1-gate-run-000000000002": {"split": "train", "variant": "y", "causes": []},
            }
        )
    )
    dest = history_from_runs(runs, labels, tmp_path / "hist")
    rows = [json.loads(x) for x in (dest / "labels.jsonl").read_text().splitlines()]
    assert rows == [
        {
            "sample_id": "tier1-gate-run-000000000001",
            "variant_id": "oom-x",
            "root_cause": "memory_limit_too_low",
            "label": "memory_limit_too_low:cartservice",
            "split": "train",
        }
    ]
    assert (dest / "tier1-gate-run-000000000001" / "incident.json").is_file()
