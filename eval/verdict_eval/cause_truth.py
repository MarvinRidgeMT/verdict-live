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
from functools import partial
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


CONFIG_SUFFIXES = ("-config", "-cm", "-configmap", "-env")


def _service_of(resource: str, service_of) -> str | None:
    """The pinned dependency graph's service for `resource`; a ConfigMap named after its
    service (`cartservice-config`) maps to that service's Deployment."""
    svc = service_of(resource)
    if svc or not resource.startswith("ConfigMap/"):
        return svc
    ns, _, name = resource.partition("/")[2].partition("/")
    for suffix in CONFIG_SUFFIXES:
        if name.endswith(suffix):
            return service_of(f"Deployment/{ns}/{name[: -len(suffix)]}")
    return None


def _service_match(truth: list[str], probs: dict[str, float], service_of) -> list[str]:
    """Match at cause + service, the way tier1_gate's `right` and the eval's `covered` compare
    services rather than objects: a true key whose label matches one of the agent's candidate
    keys on the same service (e.g. truth names the Service or ConfigMap, the agent names the
    Deployment) becomes that candidate's key (the most probable one if several). Anything
    else stays as it is, so a real miss is still a miss."""
    out = []
    for key in truth:
        label, _, res = key.partition("@")
        svc = service_of(res)
        same = [
            k
            for k in probs
            if svc and k.partition("@")[0] == label and service_of(k.partition("@")[2]) == svc
        ]
        out.append(max(same, key=lambda k: (probs[k], k)) if same and key not in probs else key)
    return sorted(set(out))


def export_runs(runs: Path, labels: Path, match: str = "object") -> Path:
    """`labels` is the labels file the eval writes for Tier 1 train runs (the format
    verdict_eval.tier1_fit reads; tier1_gate writes tier1-gate-labels.json):
        {"<run dir name>": {"split": "train", "causes": [{"cause_label", "target"}]}}
    It lives outside the run dirs: the agent reads its run dir, so labels there would leak.
    Only train entries whose run dir holds tier1_probs.json are exported. `match="service"`
    rewrites true keys to the agent's same-cause, same-service candidate (`_service_match`)."""
    out = runs / "cause_truth.jsonl"
    doc = json.loads(labels.read_text(encoding="utf-8"))
    lines = []
    for run_dir, entry in sorted(doc.items()):
        if entry.get("split") != "train":
            continue
        truth = sorted(f"{c['cause_label']}@{c['target']}" for c in entry.get("causes") or [])
        probs_file = runs / run_dir / "tier1_probs.json"
        if truth and probs_file.is_file():
            if match == "service":
                from agent.tier1.depgraph import DepGraph  # noqa: PLC0415

                graph = DepGraph.load_pinned()
                probs = json.loads(probs_file.read_text(encoding="utf-8")).get("probs") or {}
                truth = _service_match(
                    truth, probs, partial(_service_of, service_of=graph.service_of)
                )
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
    p.add_argument(
        "--match",
        choices=["object", "service"],
        default="object",
        help="service: a true key matches the agent's same-cause candidate on the same service",
    )
    args = ap.parse_args(argv)
    if args.cmd == "history":
        out = export_history(args.history)
    else:
        out = export_runs(args.runs, args.labels, args.match)
    print(f"wrote {out} ({sum(1 for _ in out.open())} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
