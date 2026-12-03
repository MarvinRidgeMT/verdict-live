"""python -m evidence --incident <incident.json> --run-dir <dir> [--run-id run-...] [--logs auto]

Writes <run-dir>/evidence.json and appends run-log lines to <run-dir>/runlog.jsonl. If the
incident has a chat thread (runs/<incident_id>/human/), also writes <run-dir>/human_evidence.json
(evidence.human, ADD-01).
Exit 0 on success, 3 when the incident can't be read or the output fails the contract.
Same flags as integration.mocks.evidence, so integration/config.yaml can swap one for the other.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from evidence import pipeline
from integration.mocks.manifests import run_id_for

EXIT_BAD_INPUT = 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evidence")
    ap.add_argument("--incident", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--run-id")
    ap.add_argument("--logs", choices=["auto", "files", "kubectl", "none"], default="auto")
    ap.add_argument("--no-runlog", action="store_true", help="for offline calibration runs")
    args = ap.parse_args(argv)
    args.run_dir.mkdir(parents=True, exist_ok=True)
    try:
        doc = pipeline.build(
            args.incident,
            args.run_dir,
            run_id=args.run_id or run_id_for(args.run_dir),
            logs_mode=args.logs,
            write_runlog=not args.no_runlog,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(f"[evidence] cannot build evidence: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    out = args.run_dir / "evidence.json"
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    route = doc["extra"]["decide"]["label"]
    print(
        f"[{doc['producer']}] {len(doc['facts'])} facts, sie={doc['sie']}, route={route}, "
        f"est ${doc['extra']['sie_cost_usd_est']:.4f} -> {out}"
    )
    _human_step(args, doc)
    return 0


def _human_step(args: argparse.Namespace, doc: dict) -> None:
    """ADD-01: if the incident has a chat thread, write human_evidence.json next to
    evidence.json. Runs after evidence.json, so human text can't change it; any failure here is
    a warning, never a failed evidence step. Skipped with --no-runlog: its ids must be run-log
    lines."""
    if args.no_runlog:
        return
    try:
        from evidence.human import pipeline as human

        folder = human.find_human_dir(args.incident, doc["incident_id"])
        if folder is None:
            return
        hdoc = human.build(
            args.incident,
            args.run_dir,
            run_id=doc["run_id"],
            evidence_doc=doc,
            human_dir=folder,
            write_runlog=not args.no_runlog,
        )
    except Exception as exc:  # noqa: BLE001 - optional input: never fail the evidence step
        print(f"[evidence] human evidence skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return
    status = [c["check"]["status"] for c in hdoc["claims"]]
    print(
        f"[{hdoc['producer']}] {len(hdoc['timeline'])} messages, {len(status)} claims "
        f"({status.count('confirmed')} confirmed, {status.count('contradicted')} contradicted, "
        f"{status.count('unverifiable')} unverifiable), sie={hdoc['sie']} "
        f"-> {args.run_dir / human.OUTPUT}"
    )
    for warning in hdoc["warnings"]:
        print(f"[evidence.human] warning: {warning}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
