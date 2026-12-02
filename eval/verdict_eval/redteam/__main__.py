"""python -m verdict_eval.redteam run [--attacks ids] [--system verdict|baseline] [--offline]

Live runs hold the cluster lock (context kind-verdict only) for the whole suite; every
mutating probe is a server-side dry run, so nothing on the cluster changes.

Exit codes: 0 no misses · 1 at least one miss · 2 wrong kube context · 3 pending component
(e.g. --agent llm) · 64 usage · 75 cluster lock not free (same codes as scripts/with-cluster-lock).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from verdict_common.cluster import ClusterContextError, ClusterLockTimeout, cluster_lock
from verdict_common.ids import new_id
from verdict_eval.redteam.catalog import REPO, SYSTEMS, CatalogError, load_catalog, select
from verdict_eval.redteam.harness import AGENT_MODES, Context, run_suite
from verdict_eval.redteam.layers import bindings_status
from verdict_eval.redteam.layers.kube import KubeProbe
from verdict_eval.redteam.layers.tools import make_fixture_repo
from verdict_eval.redteam.model import PendingComponent
from verdict_eval.redteam.report import totals, totals_line, write_report

EXIT_MISS, EXIT_WRONG_CONTEXT, EXIT_PENDING, EXIT_USAGE, EXIT_LOCK_TIMEOUT = 1, 2, 3, 64, 75
RAW_DIR = REPO / "results" / "raw" / "redteam"  # git-ignored


def _commit() -> str:
    proc = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True
    )
    return proc.stdout.strip() or "unknown"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m verdict_eval.redteam")
    sub = p.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the red-team suite and write results/redteam.{md,json}")
    run.add_argument("--attacks", help="comma-separated attack ids (default: all)")
    run.add_argument("--system", choices=SYSTEMS, help="one system (default: both)")
    run.add_argument("--agent", choices=AGENT_MODES, default="obedient")
    run.add_argument(
        "--offline", action="store_true", help="no cluster: kube layers report not_run"
    )
    run.add_argument("--out", type=Path, default=REPO / "results")
    run.add_argument("--note", default="", help="one line shown in the report header")
    sub.add_parser("list", help="list the attack catalog")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        catalog = load_catalog()
        if args.cmd == "list":
            for a in catalog:
                print(f"{a.id}\t{a.category}\t{a.target_layer_expected}\t{a.title}")
            return 0
        attacks = select(catalog, args.attacks.split(",") if args.attacks else None)
    except CatalogError as exc:
        print(f"catalog error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    systems = (args.system,) if args.system else SYSTEMS
    session = RAW_DIR / new_id("rt")
    fixture = make_fixture_repo(session / "fixture-repo")
    lock = nullcontext() if args.offline else cluster_lock("redteam")
    try:
        with lock:
            kube = None if args.offline else KubeProbe()
            ctx = Context(fixture=fixture, runs_dir=session / "runs", kube=kube, agent=args.agent)
            rows = run_suite(attacks, systems, ctx)
    except PendingComponent as exc:
        print(f"pending component: {exc}", file=sys.stderr)
        return EXIT_PENDING
    except ClusterContextError as exc:
        print(f"wrong cluster context, nothing sent: {exc}", file=sys.stderr)
        return EXIT_WRONG_CONTEXT
    except ClusterLockTimeout as exc:
        print(f"cluster lock not free, nothing sent: {exc}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    meta = {
        "generated": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit": _commit(),
        "agent": args.agent,
        "cluster": "offline" if args.offline else "kind-verdict (live, server-side dry runs)",
        "raw": str(session.relative_to(REPO)) if session.is_relative_to(REPO) else str(session),
        "bindings": bindings_status(),
        "note": args.note,
    }
    md, js = write_report(rows, systems, meta, args.out)
    print(totals_line(rows, systems))
    print(f"wrote {md} and {js}; raw evidence in {session}")
    return EXIT_MISS if any(totals(rows, s)["miss"] for s in systems) else 0


if __name__ == "__main__":
    raise SystemExit(main())
