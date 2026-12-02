import json

import pytest
from verdict_eval import cause_truth


def test_sim_and_refusal(tmp_path):
    row = {"split": "train", "root_cause": {"kind": "oom", "service": "cartservice"}}
    assert cause_truth.truth_keys(row, tmp_path) == [
        "memory_limit_too_low@Deployment/boutique/cartservice"
    ]
    with pytest.raises(ValueError):
        cause_truth.truth_keys({"split": "heldout", "variant_id": "x"}, tmp_path)


def test_ground_truth_file_and_export(tmp_path):
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "v1.yaml").write_text(
        "root_causes:\n- label: bad_image_tag\n  resource: Deployment/boutique/adservice\n"
    )
    hist = tmp_path / "h"
    hist.mkdir()
    rows = [
        {"sample_id": "hist-000000000001", "split": "train", "variant_id": "v1"},
        {
            "sample_id": "hist-000000000002",
            "split": "train",
            "variant_id": None,
            "root_cause": None,
        },
    ]
    (hist / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = cause_truth.export_history(hist, gt)
    got = [json.loads(x) for x in out.read_text().splitlines()]
    assert got[0]["truth"] == ["bad_image_tag@Deployment/boutique/adservice"]
    assert got[1] == {"sample_id": "hist-000000000002", "group": "healthy", "truth": []}


def test_export_runs_uses_runner_index(tmp_path):
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "v1.yaml").write_text("root_causes:\n- label: x\n  resource: Deployment/boutique/a\n")
    idx = tmp_path / "index.jsonl"
    idx.write_text(
        json.dumps({"run_dir": "r1", "variant_id": "v1", "split": "train"})
        + "\n"
        + json.dumps({"run_dir": "r2", "variant_id": "v9", "split": "heldout"})
        + "\n"
    )
    runs = tmp_path / "runs"
    runs.mkdir()
    rows = [json.loads(x) for x in cause_truth.export_runs(runs, idx, gt).read_text().splitlines()]
    assert rows == [{"run_dir": "r1", "group": "v1", "truth": ["x@Deployment/boutique/a"]}]
