import json
from pathlib import Path

import pytest
from itbench_fixtures import write_scenario
from verdict_eval.itbench.__main__ import main

GT = """\
groups:
  - id: cart-deployment-1
    kind: Deployment
    namespace: otel-demo
    filter: [cart]
    root_cause: true
  - id: cart-service-1
    kind: Service
    namespace: otel-demo
    filter: ['cart\\b']
aliases:
  - [cart-deployment-1, cart-service-1]
"""


def _gt_dir(root: Path, scenarios: list[str]) -> Path:
    for s in scenarios:
        d = root / "sre" / s
        d.mkdir(parents=True)
        (d / "ground_truth.yaml").write_text(GT)
    return root


def _write_output(root: Path, scenario: str, repeat: int, names: list[str] | None) -> None:
    d = root / scenario / str(repeat)
    d.mkdir(parents=True)
    if names is None:
        (d / "agent_output.json").write_text("{not json")
        return
    ents = [{"name": n, "contributing_factor": True} for n in names]
    (d / "agent_output.json").write_text(json.dumps({"entities": ents}))


def test_score_cli_on_hand_made_outputs(tmp_path, capsys):
    gt = _gt_dir(tmp_path / "gt", ["Scenario-1", "Scenario-2"])
    out = tmp_path / "outputs"
    for r in range(3):
        _write_output(out, "Scenario-1", r, ["otel-demo/Deployment/cart"])  # 1.0 each
    _write_output(out, "Scenario-2", 0, ["otel-demo/Service/cart", "otel-demo/Pod/x"])  # 0.5
    _write_output(out, "Scenario-2", 1, [])  # 0.0
    _write_output(out, "Scenario-2", 2, None)  # unreadable -> 0.0

    assert main(["score", "--outputs", str(out), "--ground-truth", str(gt)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mean"] == pytest.approx((1.0 + 0.5 / 3) / 2)
    assert report["n_tasks"] == 2
    assert report["n_repeats"] == 6
    assert report["unreadable"] == ["Scenario-2/2"]
    assert report["missing"] == []
    assert len(report["repeats"]) == 6


def test_missing_runs_score_zero(tmp_path, capsys):
    # A crashed or never-written run is a 0, as in the published metric, not a smaller task set.
    gt = _gt_dir(tmp_path / "gt", ["Scenario-1", "Scenario-2"])
    out = tmp_path / "outputs"
    _write_output(out, "Scenario-1", 0, ["otel-demo/Deployment/cart"])
    _write_output(out, "Scenario-1", 7, ["otel-demo/Deployment/cart"])  # beyond --repeats
    argv = ["score", "--outputs", str(out), "--ground-truth", str(gt), "--repeats", "2"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["missing"] == ["Scenario-1/1", "Scenario-2/0", "Scenario-2/1"]
    assert report["extra"] == ["Scenario-1/7"]
    assert report["n_tasks"] == 2
    assert report["n_repeats"] == 4
    assert report["mean"] == pytest.approx((0.5 + 0.0) / 2)


def test_stated_subset(tmp_path, capsys):
    gt = _gt_dir(tmp_path / "gt", ["Scenario-1", "Scenario-2"])
    out = tmp_path / "outputs"
    _write_output(out, "Scenario-1", 0, ["otel-demo/Deployment/cart"])
    argv = ["score", "--outputs", str(out), "--ground-truth", str(gt), "--repeats", "1"]
    assert main([*argv, "--scenarios", "Scenario-1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["mean"], report["n_tasks"], report["missing"]) == (1.0, 1, [])
    assert report["config"]["scenarios"] == ["Scenario-1"]


def test_subset_naming_unknown_task_fails(tmp_path, capsys):
    gt = _gt_dir(tmp_path / "gt", ["Scenario-1"])
    argv = ["score", "--outputs", str(tmp_path), "--ground-truth", str(gt), "--scenarios", "X-9"]
    assert main(argv) == 2
    assert "X-9" in capsys.readouterr().err


def test_prepare_and_incident(tmp_path, capsys):
    snaps = tmp_path / "snapshots"
    write_scenario(snaps / "sre")
    cache = tmp_path / "cache"
    argv = ["--snapshots", str(snaps), "--cache", str(cache)]
    assert main([*argv, "prepare"]) == 0
    assert "Scenario-77" in capsys.readouterr().out
    assert list(cache.glob("*.sqlite"))

    out = tmp_path / "incident.json"
    assert main([*argv, "incident", "--scenario", "Scenario-77", "--out", str(out)]) == 0
    incident = json.loads(out.read_text())
    assert incident["incident_id"].startswith("inc-")
    assert "Scenario-77" not in out.read_text()


def test_unknown_scenario_fails_cleanly(tmp_path, capsys):
    argv = ["--snapshots", str(tmp_path), "--cache", str(tmp_path / "c")]
    assert main([*argv, "incident", "--scenario", "Scenario-404", "--out", "x.json"]) == 2
    assert "Scenario-404" in capsys.readouterr().err


def test_n_boot_must_be_positive(tmp_path):
    with pytest.raises(SystemExit):
        main(["score", "--outputs", str(tmp_path), "--n-boot", "0"])


def test_aggregate_rejects_nonpositive_n_boot():
    from verdict_eval.itbench.gt import GroundTruth, Group
    from verdict_eval.itbench.scorer import aggregate, score_repeat

    g = Group("a-1", "Deployment", "ns", ("a",), True)
    gt = GroundTruth("Scenario-1", {"a-1": g}, (frozenset({"a-1"}),))
    with pytest.raises(ValueError):
        aggregate([score_repeat(gt, {}, 0)], n_boot=0)
