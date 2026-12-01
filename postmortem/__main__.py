"""CLI: python -m postmortem --run-dir runs/<incident_id> [--no-memory] [--llm-summary]

Exit codes: 0 written; 1 citation check failed (postmortem.md/.json not written; the
postmortem.source run-log lines for files it read stay, since those reads happened);
2 bad or missing input; 3 internal error (a bug: please report the traceback).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

from postmortem.build import build_postmortem
from postmortem.citations import check
from postmortem.load import RunInputError, load_run, read_runlog
from postmortem.memory import write_memory
from postmortem.render import to_json, to_markdown


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except Exception:  # keep exit 1 meaning "citation check failed" only
        print("postmortem: internal error:", file=sys.stderr)
        traceback.print_exc()
        return 3


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="python -m postmortem", description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path, help="runs/<incident_id>")
    parser.add_argument("--no-memory", action="store_true", help="don't write incident memory")
    parser.add_argument(
        "--llm-summary",
        action="store_true",
        help="let a model write the summary (falls back to the template if it cites badly)",
    )
    args = parser.parse_args(argv)
    try:
        bundle = load_run(args.run_dir)
        writer = None
        if args.llm_summary or os.environ.get("VERDICT_POSTMORTEM_LLM") == "1":
            from postmortem.summary_llm import model_writer

            writer = model_writer(bundle)
        pm = build_postmortem(bundle, summary_writer=writer)
    except (RunInputError, ValueError, KeyError) as exc:
        print(f"postmortem: {exc}", file=sys.stderr)
        return 2
    markdown = to_markdown(pm)
    known = {x["evidence_id"] for x in read_runlog(args.run_dir / "runlog.jsonl", pm.incident_id)}
    problems = check(markdown, known)
    if problems:
        print("postmortem: citation check failed, nothing written:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    doc = to_json(pm)
    _write_atomic(args.run_dir / "postmortem.json", json.dumps(doc, indent=2) + "\n")
    _write_atomic(args.run_dir / "postmortem.md", markdown)
    print(f"wrote {args.run_dir / 'postmortem.md'} and postmortem.json")
    if not args.no_memory:
        print(f"incident memory: {write_memory(doc, args.run_dir)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
