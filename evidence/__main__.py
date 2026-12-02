"""python -m evidence --incident <incident.json> --run-dir <dir> [--run-id run-...] [--logs auto]

Writes <run-dir>/evidence.json and appends run-log lines to <run-dir>/runlog.jsonl.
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
