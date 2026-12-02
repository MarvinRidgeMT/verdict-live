"""Offline training and calibration from TRAIN history. Never imported by the runtime pipeline.

    uv run python -m verdict_eval.cause_truth history --history data/history   # eval side
    python -m evidence.calibrate fit --history data/history   # cause model, conformal, memory
    python -m evidence.calibrate report --history data/history  # same, writes nothing
    uv run python -m verdict_eval.cause_truth runs --runs runs --labels <tier1 labels json>
    python -m evidence.calibrate fit-tier1 --runs runs          # conformal on Tier 1 probs

True causes come only from <dir>/cause_truth.jsonl, which eval/verdict_eval/cause_truth.py
exports for TRAIN rows (the gt-path guard keeps answer files out of this package). Runtime
modules never import this one (evidence/tests/test_leaks.py).

Cause model: LOVO (leave one variant out) — each variant's samples are scored by a model fit
on the other variants, and those out-of-variant scores are what the conformal step calibrates
on, so q_hat reflects unseen variants rather than memorised ones.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from evidence import cause_scores, config, conformal, features, memory, pipeline
from evidence.features import FEATURES
from verdict_common.ids import new_id

TRUTH_FILE = "cause_truth.jsonl"  # written by `python -m verdict_eval.cause_truth` (eval/)


def load_truth(directory: Path) -> dict[str, dict[str, Any]]:
    """{sample_id or run_dir: {"group", "truth": frozenset}} from the eval-side export. The
    exporter only writes train rows; this package never reads the answer files themselves."""
    path = directory / TRUTH_FILE
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} missing: run `uv run python -m verdict_eval.cause_truth ...` first"
        )
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            key = row.get("sample_id") or row.get("run_dir")
            out[key] = {"group": row.get("group") or "", "truth": frozenset(row["truth"])}
    return out


def sample_signals(history: Path, row: dict[str, Any], tmp: Path) -> tuple[dict, dict, str]:
    """Run the pipeline on one sample (no run log) and return (signals, evidence, signature)."""
    sample = history / row["sample_id"]
    doc = pipeline.build(
        sample / "incident.json",
        tmp,
        run_id=new_id("run"),
        logs_mode="files",
        write_runlog=False,
        memory_k=0,
    )
    incident = json.loads((sample / "incident.json").read_text(encoding="utf-8"))
    logs_by_service: dict[str, list[str]] = defaultdict(list)
    from evidence import graph, logs  # noqa: PLC0415

    for ptr in incident.get("log_pointers") or []:
        lt = logs.read(ptr, sample / "logs", "files")
        if lt:
            logs_by_service[graph.service_of_pod(ptr["pod"]) or ptr["pod"]].extend(lt.lines)
    sig = features.collect(incident, doc["facts"], logs_by_service)
    signature = " ".join(
        f["text"] for f in doc["facts"] if not f["kind"].startswith(("class.", "change.", "alert."))
    )
    return sig, doc, signature


def dataset(history: Path, tmp: Path):
    """Per-sample records: signals per target, truth keys, variant group, signature."""
    out = []
    for sid, t in load_truth(history).items():
        if not (history / sid).is_dir():
            continue
        row = {"sample_id": sid}
        sig, _doc, signature = sample_signals(history, row, tmp)
        truth = t["truth"]
        for key in truth:  # make sure every true target is a candidate (score 'none' otherwise)
            svc = key.rsplit("/", 1)[-1]
            sig.setdefault(svc, features.TargetSignals(svc))
        out.append(
            {"row": row, "sig": sig, "truth": truth, "signature": signature, "group": t["group"]}
        )
    return out


def _xy(records):
    cls = cause_scores.classes()
    xs, ys = [], []
    for r in records:
        true_by_svc = {k.rsplit("/", 1)[-1]: k.split("@", 1)[0] for k in r["truth"]}
        for svc, s in r["sig"].items():
            label = true_by_svc.get(svc, cause_scores.NONE)
            if label not in cls:
                continue
            xs.append(s.vector())
            ys.append(cls.index(label))
    return np.array(xs).reshape(-1, len(FEATURES)), ys


def lovo_scores(records, l2: float) -> list[dict[str, float]]:
    groups = sorted({r["group"] for r in records})
    scored: list[dict[str, float] | None] = [None] * len(records)
    for g in groups:
        train = [r for r in records if r["group"] != g]
        x, y = _xy(train)
        model = cause_scores.fit(x, y, l2=l2) if len(y) else cause_scores.CauseModel.prior()
        for i, r in enumerate(records):
            if r["group"] == g:
                scored[i] = cause_scores.score_targets(r["sig"], model, top=50)
    return [s or {} for s in scored]


def cmd_fit(args: argparse.Namespace) -> int:
    history = Path(args.history)
    records = dataset(history, Path(args.tmp))
    if not records:
        print(f"no train samples under {history}", file=sys.stderr)
        return 2
    lovo = lovo_scores(records, args.l2)
    examples = [
        conformal.Example(s, r["truth"], r["group"])
        for s, r in zip(lovo, records, strict=True)
        if r["truth"]
    ]
    top1 = Counter()
    for ex in examples:
        best = max(ex.scores.items(), key=lambda kv: kv[1])[0] if ex.scores else None
        top1[best in ex.truth] += 1
    cal = conformal.fit(
        examples,
        alpha=args.alpha,
        method=args.method,
        score_source="evidence",
        notes={
            "history": str(history),
            "variants": len({e.group for e in examples}),
            "sie": config.settings().sie_on,
            "l2": args.l2,
        },
    )
    x, y = _xy(records)
    final = cause_scores.fit(x, y, l2=args.l2)
    final.meta |= {"variants": len({r["group"] for r in records}), "samples": len(records)}
    if not args.dry_run:
        final.save()
        digest = conformal.save(cal, conformal.EVIDENCE_CALIBRATION_PATH)
        memory.save(
            [
                {
                    "id": new_id("mem"),
                    "signature": r["signature"][:2000],
                    "cause": sorted(r["truth"])[0].split("@")[0] if r["truth"] else "healthy",
                    "service": sorted(r["truth"])[0].rsplit("/", 1)[-1] if r["truth"] else None,
                }
                for r in records
            ]
        )
    else:
        digest = "(dry run)"
    rep = conformal.report(examples, cal)
    print(
        json.dumps(
            {
                "samples": len(records),
                "cause_examples": len(examples),
                "lovo_top1": round(top1[True] / max(1, len(examples)), 3),
                "q_hat": cal.q_hat,
                "conformal_lovo": rep,
                "sha256": digest,
            },
            indent=1,
        )
    )
    return 0


def tier1_examples(runs: Path) -> list[conformal.Example]:
    """Train runs where the agent dumped tier1_probs.json ({"probs": {key: p}}) in its run dir;
    truth from <runs>/cause_truth.jsonl (keyed by run dir name under <runs>)."""
    truth = load_truth(runs)
    out = []
    for rel, t in sorted(truth.items()):
        probs_file = runs / rel / "tier1_probs.json"
        if not probs_file.is_file() or not t["truth"]:
            continue
        probs = json.loads(probs_file.read_text(encoding="utf-8")).get("probs") or {}
        out.append(
            conformal.Example({k: float(v) for k, v in probs.items()}, t["truth"], t["group"])
        )
    return out


def cmd_fit_tier1(args: argparse.Namespace) -> int:
    examples = tier1_examples(Path(args.runs))
    if len(examples) < 10:
        print(
            f"only {len(examples)} Tier 1 train runs with tier1_probs.json; need >= 10",
            file=sys.stderr,
        )
        return 2
    cal = conformal.fit(
        examples,
        alpha=args.alpha,
        method=args.method,
        score_source="tier1",
        notes={"runs": str(args.runs), "variants": len({e.group for e in examples})},
    )
    digest = "(dry run)" if args.dry_run else conformal.save(cal)
    print(
        json.dumps(
            {
                "examples": len(examples),
                "q_hat": cal.q_hat,
                "in_sample": conformal.report(examples, cal),
                "sha256": digest,
            },
            indent=1,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evidence.calibrate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fit", "report"):
        p = sub.add_parser(name)
        p.add_argument("--history", default="data/history")
        p.add_argument("--tmp", default=".cache/evidence/calibrate")
        p.add_argument("--alpha", type=float, default=0.1)
        p.add_argument("--method", choices=conformal.METHODS, default="lac")
        p.add_argument("--l2", type=float, default=1.0)
        p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("fit-tier1")
    p.add_argument("--runs", default="runs")
    p.add_argument("--alpha", type=float, default=0.1)
    p.add_argument("--method", choices=conformal.METHODS, default="lac")
    p.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "report":
        args.dry_run = True
    return {"fit": cmd_fit, "report": cmd_fit, "fit-tier1": cmd_fit_tier1}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
