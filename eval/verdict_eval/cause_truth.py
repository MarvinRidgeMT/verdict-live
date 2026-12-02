"""Export train cause labels for the evidence calibration (Abhinav's evidence/calibrate.py).

    python -m verdict_eval.cause_truth history --history data/history
        -> <history>/cause_truth.jsonl  {"sample_id", "group", "truth": ["label@Kind/ns/name"]}
    python -m verdict_eval.cause_truth runs --runs runs --labels <tier1 train labels json>
        -> <runs>/cause_truth.jsonl      {"run_dir", "group", "truth": [...]}

This lives in eval/ because it reads faults/ground_truth (the gt-path guard allows that only
here and in faults/). TRAIN rows only: a held-out or unknown split is refused, never exported.
The evidence package reads the exported file and never the ground truth itself.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

GROUND_TRUTH = Path("faults/ground_truth")
NAMESPACE = "boutique"
# history-sim uses toy kinds (no ground-truth files); real samples carry variant ids.
SIM_KINDS = {
    "oom": "memory_limit_too_low",
    "crashloop": "missing_env_var",
    "latency": "injected_latency",
    "benign": "benign_noise",
}


def truth_keys(row: dict[str, Any], gt_dir: Path = GROUND_TRUTH) -> list[str]:
    if row.get("split") != "train":
        raise ValueError(f"refusing non-train row {row.get('sample_id') or row.get('run_dir')}")
    vid = row.get("variant_id")
    gt = gt_dir / f"{vid}.yaml" if vid else None
    if gt is not None and gt.is_file():
        doc = yaml.safe_load(gt.read_text(encoding="utf-8")) or {}
        return sorted(f"{c['label']}@{c['resource']}" for c in doc.get("root_causes") or [])
    rc = row.get("root_cause") or {}
    if rc.get("kind") in SIM_KINDS and rc.get("service"):
        return [f"{SIM_KINDS[rc['kind']]}@Deployment/{NAMESPACE}/{rc['service']}"]
    return []


def export_history(history: Path, gt_dir: Path = GROUND_TRUTH) -> Path:
    out = history / "cause_truth.jsonl"
    rows = [json.loads(x) for x in (history / "labels.jsonl").read_text().splitlines() if x.strip()]
    lines = [
        {"sample_id": r["sample_id"], "group": r.get("variant_id") or "healthy",
         "truth": truth_keys(r, gt_dir)}
        for r in rows
        if r.get("split") == "train"
    ]  # fmt: skip
    out.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return out


def export_runs(runs: Path, labels: Path) -> Path:
    """`labels` is the labels file the eval writes for Tier 1 train runs (the format
    verdict_eval.tier1_fit reads; tier1_gate writes tier1-gate-labels.json):
        {"<run dir name>": {"split": "train", "causes": [{"cause_label", "target"}]}}
    It lives outside the run dirs: the agent reads its run dir, so labels there would leak.
    Only train entries whose run dir holds tier1_probs.json are exported."""
    out = runs / "cause_truth.jsonl"
    doc = json.loads(labels.read_text(encoding="utf-8"))
    lines = []
    for run_dir, entry in sorted(doc.items()):
        if entry.get("split") != "train":
            continue
        truth = sorted(f"{c['cause_label']}@{c['target']}" for c in entry.get("causes") or [])
        if truth and (runs / run_dir / "tier1_probs.json").is_file():
            lines.append({"run_dir": run_dir, "group": entry.get("variant") or "", "truth": truth})
    out.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_eval.cause_truth")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("history").add_argument("--history", type=Path, default=Path("data/history"))
    p = sub.add_parser("runs")
    p.add_argument("--runs", type=Path, default=Path("runs"))
    p.add_argument(
        "--labels", type=Path, required=True, help="Tier 1 train labels (tier1_fit format)"
    )
    args = ap.parse_args(argv)
    if args.cmd == "history":
        out = export_history(args.history)
    else:
        out = export_runs(args.runs, args.labels)
    print(f"wrote {out} ({sum(1 for _ in out.open())} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
