"""CLI: python -m postmortem --run <run folder | run id> [--no-memory] [--no-llm] [--route R]

Writes runs/<incident_id>/report.md and report.json (contracts/report.schema.json).
`make report RUN=<id>` runs this. Exit codes: 0 written (also when the claim check failed
and the code-only fallback was written: a warning says so); 2 bad or missing input;
3 internal error, including a code-only report that fails the claim check (a bug: please
report the traceback).
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback

from postmortem.load import RunInputError, load_run
from postmortem.memory import write_atomic, write_memory
from postmortem.pipeline import generate
from postmortem.summary_llm import ROUTES, model_writer


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except Exception:
        print("report: internal error:", file=sys.stderr)
        traceback.print_exc()
        return 3


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="python -m postmortem", description=__doc__)
    parser.add_argument("--run", required=True, help="runs/<run_id>/ (or the run id)")
    parser.add_argument("--no-memory", action="store_true", help="don't write incident memory")
    parser.add_argument(
        "--no-llm", action="store_true", help="template summary; no model call (eval, tests)"
    )
    parser.add_argument("--route", choices=ROUTES, default="claude_code", help="model route")
    args = parser.parse_args(argv)
    try:
        bundle = load_run(args.run)
    except (RunInputError, ValueError) as exc:  # bad or missing input: nothing was written
        print(f"report: {exc}", file=sys.stderr)
        return 2
    writer = None if args.no_llm else model_writer(bundle, route=args.route)
    result = generate(bundle, summary_writer=writer)  # any error here is ours: exit 3
    out = bundle.incident_dir or bundle.run_dir
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / "report.json", json.dumps(result.doc, indent=2) + "\n")
    write_atomic(out / "report.md", result.markdown)
    print(f"wrote {out / 'report.md'} and report.json ({result.doc['generated_by']})")
    if not result.doc["claim_check"]["passed"]:
        failed = len(result.doc["claim_check"]["failures"])
        print(
            f"report: warning: claim check failed on {failed} sentence(s); wrote the code-only "
            "fallback (failures are in report.json and the run log)",
            file=sys.stderr,
        )
    if not args.no_memory:
        print(f"incident memory: {write_memory(result.doc, bundle)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
