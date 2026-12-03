"""Run the Tier 1 train batch on several cluster slots and merge the results.

Each slot (docs/platform/multi-cluster.md) runs `verdict_eval.tier1_gate` on its own variants
with its own `--out` and `runs/`, so no two slots ever write the same file. Then:

    # split the variant list into N shard files (round-robin, order kept within a shard)
    uv run python -m verdict_eval.tier1_shards split --shards 3 --out-dir results/t1-shards \
        < results/t1-train-rest.txt

    # merge each slot's labels into one file and link every slot's run dirs into one runs dir
    uv run python -m verdict_eval.tier1_shards merge \
        --slot <checkout>:<out dir> --slot ... --out results/tier1-train-merged

The merged dir holds `tier1-gate-labels.json` (tier1_fit / cause_truth format) and `runs/`
with one symlink per run, ready for `make evidence-calibrate-tier1 EV_RUNS=<out>/runs
EV_LABELS=<out>/tier1-gate-labels.json` and `tier1_fit --runs <out>/runs/* --labels ...`.
Variant ids are opaque here: they are only read from and written to files, never printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

LABELS = "tier1-gate-labels.json"
RUN_PREFIX = "tier1-gate-"


class MergeConflict(ValueError):
    """Two slots recorded different labels for the same run id."""


def split(variants: list[str], shards: int) -> list[list[str]]:
    if shards < 1:
        raise ValueError("shards must be >= 1")
    out: list[list[str]] = [[] for _ in range(shards)]
    for i, variant in enumerate(variants):
        out[i % shards].append(variant)
    return out


def merge_labels(files: list[Path]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for path in files:
        for run, label in json.loads(path.read_text(encoding="utf-8")).items():
            if run in merged and merged[run] != label:
                raise MergeConflict(f"{run}: different labels in {path} and an earlier file")
            merged[run] = label
    return merged


def link_runs(run_ids: list[str], runs_dirs: list[Path], dest: Path) -> list[str]:
    """Symlink dest/<run> -> <the one runs dir holding it>. Returns run ids not found."""
    dest.mkdir(parents=True, exist_ok=True)
    missing = []
    for run in run_ids:
        if not run.startswith(RUN_PREFIX) or "/" in run or run.startswith("."):
            raise MergeConflict(f"refusing run id {run!r}: not a {RUN_PREFIX}<id> name")
        found = [d / run for d in runs_dirs if (d / run).is_dir()]
        if len(found) > 1:
            raise MergeConflict(f"{run} exists in more than one runs dir")
        if not found:
            missing.append(run)
            continue
        link = dest / run
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(found[0].resolve())
    return missing


def _slot(arg: str) -> tuple[Path, Path]:
    checkout, sep, out = arg.partition(":")
    if not sep:
        raise argparse.ArgumentTypeError("--slot is <checkout>:<out dir relative to it>")
    root = Path(checkout).expanduser().resolve()
    return root, root / out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("split", help="variant ids on stdin -> <out-dir>/shard-<i>.txt")
    sp.add_argument("--shards", type=int, required=True)
    sp.add_argument("--out-dir", type=Path, required=True)
    mp = sub.add_parser("merge", help="merge per-slot labels and link their runs")
    mp.add_argument("--slot", type=_slot, action="append", required=True)
    mp.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    if args.cmd == "split":
        variants = [v for v in sys.stdin.read().split() if v]
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for i, shard in enumerate(split(variants, args.shards), start=1):
            (args.out_dir / f"shard-{i}.txt").write_text("".join(f"{v}\n" for v in shard))
            print(f"shard-{i}.txt: {len(shard)} variants")
        return 0

    label_files = [out / LABELS for _, out in args.slot if (out / LABELS).is_file()]
    try:
        labels = merge_labels(label_files)
        runs_dirs = [root / "runs" for root, _ in args.slot]
        missing = link_runs(sorted(labels), runs_dirs, args.out / "runs")
    except MergeConflict as exc:
        print(f"merge refused: {exc}", file=sys.stderr)
        return 1
    (args.out / LABELS).write_text(json.dumps(labels, indent=1, sort_keys=True) + "\n")
    print(f"{len(labels)} labelled runs from {len(label_files)} slots -> {args.out}")
    if missing:
        print(f"warning: {len(missing)} labelled runs have no run dir in any slot", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
