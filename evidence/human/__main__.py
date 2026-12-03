"""CLI: `python -m evidence.human attach|run` (ported from abhinav/messy-input 4126060, 8fa5e49).

    python -m evidence.human attach inc-3f9a1c0b7e2d thread.jsonl --tz Asia/Kolkata --author sid
    python -m evidence.human run --incident runs/inc-…/incident.json --run-dir runs/run-…

`python -m evidence` runs the same step after evidence.json when the incident has a thread, so
`run` is only needed on its own (for example after attaching a thread to a finished run).
"""

from __future__ import annotations

import argparse
import sys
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
    from evidence.human.pipeline import run_for_run_dir

    out = run_for_run_dir(args.incident, args.run_dir)
    if out is None:
        print("error: no human/thread.jsonl for this incident", file=sys.stderr)
        return 2
    print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evidence.human")
    sub = parser.add_subparsers(dest="command", required=True)
    p_attach = sub.add_parser("attach", help="add a chat thread (.jsonl) to an incident")
    p_attach.add_argument("incident_id")
    p_attach.add_argument("paths", nargs="+")
    p_attach.add_argument("--recorded-at", help="ISO 8601 with zone; default: file mtime")
    p_attach.add_argument("--author")
    p_attach.add_argument("--tz", help="IANA zone of the writer, e.g. Asia/Kolkata")
    p_attach.set_defaults(func=_attach)
    p_run = sub.add_parser("run", help="write <run-dir>/human_evidence.json (needs evidence.json)")
    p_run.add_argument("--incident", type=Path, required=True)
    p_run.add_argument("--run-dir", type=Path, required=True)
    p_run.set_defaults(func=_run)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except AttachError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
