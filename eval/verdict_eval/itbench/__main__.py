"""ITBench-AA offline test: ``python -m verdict_eval.itbench <command>``.

- ``prepare [--scenarios ...]``: index snapshots (once; reused after)
- ``serve --scenario Scenario-N``: the verdict-read MCP server over that snapshot (stdio)
- ``incident --scenario Scenario-N --out PATH``: incident.json with an opaque id
- ``score --outputs DIR [--scenarios ...] [--repeats 3] [--lenient]``: average precision at
  full recall with a task bootstrap interval over the expected tasks x repeats (a missing run
  scores 0); ``DIR/<Scenario-N>/<repeat>/agent_output.json`` (IBM's evaluator layout)

Ground truth is imported only by ``score``, never by the commands that serve an agent.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id

REVISION = "76df38a82288f75ba9e41dc8c515033332497473"
DATA = Path(__file__).resolve().parents[3] / "data" / "itbench"
OUTPUT_NAMES = ("agent_output.json", "outputs/agent_output.json")


def _scenario_dirs(snapshots: Path, wanted: list[str] | None) -> list[Path]:
    root = snapshots / "sre"
    found = {d.name: d for d in root.iterdir() if d.is_dir()} if root.is_dir() else {}
    names = wanted or sorted(found, key=lambda n: int(n.rsplit("-", 1)[-1]))
    missing = [n for n in names if n not in found]
    if missing:
        raise FileNotFoundError(f"no snapshot for {', '.join(missing)} under {root}")
    return [found[n] for n in names]


def _open(args: argparse.Namespace, scenario: str):
    from verdict_eval.itbench.snapshot import Snapshot

    (path,) = _scenario_dirs(args.snapshots, [scenario])
    return Snapshot.open(path, args.cache)


def cmd_prepare(args: argparse.Namespace) -> int:
    from verdict_eval.itbench.snapshot import Snapshot

    for d in _scenario_dirs(args.snapshots, args.scenarios):
        t0 = time.monotonic()
        snap = Snapshot.open(d, args.cache)
        counts = {
            t: snap.query(f"SELECT count(*) AS n FROM {t}")[0]["n"]
            for t in ("objects", "events", "logs", "spans", "metrics", "alerts")
        }
        print(
            f"{d.name} {time.monotonic() - t0:.1f}s ns={snap.namespace} "
            f"start={snap.start.isoformat()} end={snap.end.isoformat()} "
            f"alerts_end={snap.alerts_end.isoformat()} {json.dumps(counts)} "
            f"rejected={json.dumps(snap.rejected)}",
            flush=True,
        )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from verdict_eval.itbench.offline_server import serve

    serve(_open(args, args.scenario))
    return 0


def cmd_incident(args: argparse.Namespace) -> int:
    from verdict_eval.itbench.adapter import build_itbench_incident

    incident_id = new_id("inc")
    incident, gaps = build_itbench_incident(_open(args, args.scenario), incident_id)
    Path(args.out).write_text(json.dumps(incident, indent=2) + "\n")
    print(f"{incident_id} written to {args.out}; schema gaps: {gaps}", file=sys.stderr)
    return 0


def _read_output(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _scenario_key(name: str) -> int:
    tail = name.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def cmd_score(args: argparse.Namespace) -> int:
    """Score every expected (task, repeat). A missing or unreadable output scores 0, as in the
    published metric; a crashed run must not shrink the task set and raise the mean."""
    from verdict_eval.itbench.gt import load_all
    from verdict_eval.itbench.scorer import aggregate, score_repeat

    truths = load_all(args.ground_truth)
    expected = args.scenarios or sorted(truths, key=_scenario_key)
    unknown = [s for s in expected if s not in truths]
    if unknown:
        raise ValueError(f"no ground truth for {', '.join(unknown)}")
    scores, unreadable, missing, extra = [], [], [], []
    for scenario in expected:
        sdir = args.outputs / scenario
        found = (
            {int(d.name) for d in sdir.iterdir() if d.name.isdigit()} if sdir.is_dir() else set()
        )
        extra += [f"{scenario}/{r}" for r in sorted(found) if r >= args.repeats]
        for repeat in range(args.repeats):
            rdir = sdir / str(repeat)
            path = next((rdir / n for n in OUTPUT_NAMES if (rdir / n).is_file()), None)
            output = _read_output(path) if path else None
            if path is None:
                missing.append(f"{scenario}/{repeat}")
            elif output is None:
                unreadable.append(f"{scenario}/{repeat}")
            scores.append(score_repeat(truths[scenario], output or {}, repeat, args.lenient))
    report = {
        **aggregate(scores, n_boot=args.n_boot, seed=args.seed),
        "missing": missing,
        "unreadable": unreadable,
        "extra": extra,
        "repeats": [asdict(s) for s in scores],
        "config": {
            "scenarios": expected,
            "repeats": args.repeats,
            "lenient": args.lenient,
            "n_boot": args.n_boot,
            "seed": args.seed,
        },
    }
    print(json.dumps(report, indent=2))
    return 0


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m verdict_eval.itbench", description=__doc__)
    p.add_argument("--snapshots", type=Path, default=DATA / REVISION / "snapshots")
    p.add_argument("--cache", type=Path, default=DATA / "cache")
    sub = p.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--scenarios", nargs="*")
    prep.set_defaults(fn=cmd_prepare)
    srv = sub.add_parser("serve")
    srv.add_argument("--scenario", required=True)
    srv.set_defaults(fn=cmd_serve)
    inc = sub.add_parser("incident")
    inc.add_argument("--scenario", required=True)
    inc.add_argument("--out", required=True)
    inc.set_defaults(fn=cmd_incident)
    sc = sub.add_parser("score")
    sc.add_argument("--outputs", type=Path, required=True)
    sc.add_argument("--ground-truth", type=Path, default=DATA / REVISION / "ground_truth")
    sc.add_argument("--scenarios", nargs="+", help="the stated task subset (default: all)")
    sc.add_argument("--repeats", type=int, default=3, help="expected repeats per task")
    sc.add_argument("--lenient", action="store_true")
    sc.add_argument("--n-boot", type=_positive_int, default=10_000)
    sc.add_argument("--seed", type=int, default=0)
    sc.set_defaults(fn=cmd_score)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return args.fn(args)
    except (FileNotFoundError, PermissionError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
