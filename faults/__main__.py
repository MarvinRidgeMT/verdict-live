"""CLI: python -m faults {list,validate,inject,clear,status,heldout-hash,verify-heldout}."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from faults import heldout, paths, records
from faults.catalog import load_catalog
from faults.engine import clear, inject
from faults.validate import validate


def _cmd_list(args: argparse.Namespace) -> int:
    # Train by default: held-out rows only on an explicit --split heldout, so a teammate
    # running `list` never sees them by accident.
    cat = load_catalog(include_heldout=args.split == "heldout")
    rows = cat.select(args.split or "train", args.family)
    print(f"{'id':28} {'family':16} {'split':8} {'method':7} {'difficulty':10} targets")
    for v in rows:
        targets = ", ".join(t.ref.split("/", 1)[1] for c in v.components for t in c.targets)
        print(f"{v.id:28} {v.family:16} {v.split:8} {v.method:7} {v.difficulty:10} {targets}")
    print(f"{len(rows)} variants")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    # --manifests is the cluster's own platform/manifests, so the resync check applies.
    manifests = Path(args.manifests) if args.manifests else None
    problems = validate(manifests=manifests, check_resync=manifests is not None)
    for prob in problems:
        print(f"FAIL {prob}")
    if problems:
        return 1
    cat = load_catalog()
    print(
        f"OK: {len(cat.variants)} variants, {len(cat.ground_truth)} ground truths "
        f"(held-out files present: {cat.heldout_present})"
    )
    return 0


def _cmd_inject(args: argparse.Namespace) -> int:
    # "-" reads the id from stdin so it never appears in `ps` output (other processes on the
    # host can read command lines). The eval and history collector use the Python API instead.
    variant_id = sys.stdin.readline().strip() if args.variant_id == "-" else args.variant_id
    rec = inject(variant_id, args.run_id)
    print(rec.run_id)  # only the opaque run id; never the variant
    return 0


def _cmd_clear(args: argparse.Namespace) -> int:
    clear(args.run_id)
    return 0


def _cmd_reset_baseline(_: argparse.Namespace) -> int:
    from faults.engine import reset_baseline

    reset_baseline()
    print("field ownership reset to Git; cluster synced and healthy")
    return 0


def _cmd_status(_: argparse.Namespace) -> int:
    runs = records.active()
    if not runs:
        print("no active injection")
    for r in runs:
        # No variant id: the mapping lives only in faults/.runs/ (see `records.py`).
        print(f"{r.run_id}  state={r.state}  since={r.created_at}")
    return 0


def _cmd_hash(_: argparse.Namespace) -> int:
    print(heldout.write_hash_file())
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        heldout.verify(Path(args.source) if args.source else paths.HELDOUT_DIR)
    except heldout.HeldoutError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    print("held-out files match faults/heldout.sha256")
    if heldout.code_changed():
        print(
            "WARNING: injector code changed since pre-registration (CODE hash differs); "
            "declare the diff under Deviations in verdict_eval/PREREGISTRATION.md"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m faults")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--split", choices=["train", "heldout"], help="default: train")
    p.add_argument("--family")
    p.set_defaults(fn=_cmd_list)
    p = sub.add_parser("validate")
    p.add_argument("--manifests", help="also plan every variant against this manifests dir")
    p.set_defaults(fn=_cmd_validate)
    p = sub.add_parser("inject")
    p.add_argument("variant_id", help="variant id, or - to read it from stdin")
    p.add_argument("--run-id")
    p.set_defaults(fn=_cmd_inject)
    p = sub.add_parser("clear")
    p.add_argument("run_id")
    p.set_defaults(fn=_cmd_clear)
    sub.add_parser("status").set_defaults(fn=_cmd_status)
    sub.add_parser(
        "reset-baseline", help="give Git sole field ownership again and re-sync (no active run)"
    ).set_defaults(fn=_cmd_reset_baseline)
    sub.add_parser("heldout-hash").set_defaults(fn=_cmd_hash)
    p = sub.add_parser("verify-heldout", help="check held-out files and code against the hash")
    p.add_argument("--source", help="held-out directory (default faults/heldout)")
    p.set_defaults(fn=_cmd_verify)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
