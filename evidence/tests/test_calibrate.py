import json
import shutil

import pytest

from evidence import calibrate
from evidence.config import REPO_ROOT

EXAMPLE = REPO_ROOT / "docs" / "examples" / "oom-train" / "incident.json"


def test_missing_truth_file_is_explained(tmp_path):
    with pytest.raises(FileNotFoundError, match="verdict_eval.cause_truth"):
        calibrate.load_truth(tmp_path)


def _history(tmp_path, n_per=6):
    """Tiny synthetic history: OOM-on-cartservice samples (from the example) and healthy ones."""
    hist = tmp_path / "hist"
    hist.mkdir()
    rows = []
    for i in range(n_per * 2):
        sid = f"hist-{i:012x}"
        d = hist / sid
        shutil.copytree(
            EXAMPLE.parent,
            d,
            ignore=shutil.ignore_patterns("apply.json", "verify.json", "manifests"),
        )
        healthy = i % 2 == 1
        if healthy:
            inc = json.loads((d / "incident.json").read_text())
            inc["pods"], inc["events"], inc["alerts"], inc["recent_commits"] = [], [], [], []
            inc["log_pointers"] = []
            (d / "incident.json").write_text(json.dumps(inc))
        rows.append(
            {
                "sample_id": sid,
                "split": "train",
                "variant_id": f"syn-{i % 3}",
                "root_cause": None if healthy else {"kind": "oom", "service": "cartservice"},
            }
        )
    truth = [
        {
            "sample_id": r["sample_id"],
            "group": r["variant_id"],
            "truth": []
            if r["root_cause"] is None
            else ["memory_limit_too_low@Deployment/boutique/cartservice"],
        }
        for r in rows
    ]
    (hist / "cause_truth.jsonl").write_text("".join(json.dumps(t) + "\n" for t in truth))
    return hist


def test_fit_dry_run_on_synthetic_history(tmp_path, capsys):
    hist = _history(tmp_path)
    rc = calibrate.main(["report", "--history", str(hist), "--tmp", str(tmp_path / "t")])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["samples"] == 12 and out["cause_examples"] == 6
    assert out["lovo_top1"] == 1.0


def test_tier1_needs_enough_runs(tmp_path, capsys):
    (tmp_path / "cause_truth.jsonl").write_text("")
    assert calibrate.main(["fit-tier1", "--runs", str(tmp_path), "--dry-run"]) == 2
