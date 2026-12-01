"""CLI: ``python -m evidence.human attach|run``.

    python -m evidence.human attach inc-3f9a1c0b7e2d thread.jsonl shot.png note.m4a \\
        --tz Asia/Kolkata --author sid --recorded-at 2026-12-03T14:05:00Z
    python -m evidence.human run inc-3f9a1c0b7e2d          # VERDICT_SIE=off for the ablation
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

from evidence.human.attach import AttachError, attach


def _attach(args: argparse.Namespace) -> int:
    for path in args.paths:
        entry = attach(
            args.incident_id,
            Path(path),
            recorded_at=args.recorded_at,
            author=args.author,
            tz=args.tz,
        )
        print(f"{entry['name']}  {entry['kind']}  sha256={entry['sha256'][:12]}")
    return 0


def _run(args: argparse.Namespace) -> int:
    from evidence.human.pipeline import OUTPUT, run

    started = time.perf_counter()
    doc = run(args.incident_id)
    elapsed = time.perf_counter() - started
    results = Counter(c["result"] for c in doc["checks"])
    cost = sum(v.get("cost_usd", 0) for v in doc["costs"].values())
    print(
        f"{OUTPUT}: {len(doc['claims'])} claims "
        f"({results['confirmed']} confirmed, {results['contradicted']} contradicted, "
        f"{results['unverifiable']} unverifiable); sie={doc['sie']}; "
        f"cost ${cost:.5f}; {elapsed:.1f}s"
    )
    for warning in doc["warnings"]:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evidence.human")
    sub = parser.add_subparsers(dest="command", required=True)
    p_attach = sub.add_parser("attach", help="add human files to an incident")
    p_attach.add_argument("incident_id")
    p_attach.add_argument("paths", nargs="+")
    p_attach.add_argument("--recorded-at", help="ISO-8601 with zone; default: file mtime")
    p_attach.add_argument("--author")
    p_attach.add_argument("--tz", help="IANA zone of the speaker, e.g. Asia/Kolkata")
    p_attach.set_defaults(func=_attach)
    p_run = sub.add_parser("run", help="build runs/<incident_id>/human_evidence.json")
    p_run.add_argument("incident_id")
    p_run.set_defaults(func=_run)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (AttachError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
