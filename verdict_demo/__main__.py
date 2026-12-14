"""CLI: python3 -m verdict_demo {doctor,run,live,warm,results,eval-full,down,scrub-check,scrub}.

Subcommands import their modules lazily so `doctor` works on a bare Python 3.9+.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "y", "on")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m verdict_demo")
    parser.add_argument("--repo", type=Path, default=Path("."), help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check prerequisites and explain fixes")
    run = sub.add_parser("run", help="the full unattended demo")
    run.add_argument("--fresh", default="", help="1 = rebuild the cluster from nothing")
    run.add_argument("--interactive", default="", help="1 = pause at approvals (video)")
    run.add_argument("--only", default="", help="comma-separated scenario ids to run")
    run.add_argument("--verbose", default="", help="1 = stream command output")
    live = sub.add_parser("live", help="the live final: three cases at once, one per slot")
    live.add_argument("--interactive", default="", help="1 = revert-commit waits for approval")
    live.add_argument("--slots", default="", help="slot per case, e.g. 1,2,3 (the default)")
    live.add_argument("--dry-run", default="", help="1 = print the plan, touch no cluster")
    warm = sub.add_parser("warm", help="refresh kubeconfigs, check status, warm up SIE")
    warm.add_argument("--slots", default="", help="slots to warm, e.g. 1,2,3 (the default)")
    res = sub.add_parser("results", help="rebuild tables/figures from results/raw offline")
    res.add_argument("--check", action="store_true", help="fail if they differ from git")
    full = sub.add_parser("eval-full", help="rerun the pre-registered held-out eval")
    full.add_argument("--yes", default="", help="1 = don't ask for confirmation")
    sub.add_parser("down", help="stop services and delete the kind cluster")
    for name in ("scrub-check", "scrub"):
        cmd = sub.add_parser(name, help="find (scrub-check) or redact (scrub) secrets")
        cmd.add_argument("paths", nargs="*", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "doctor":
        from verdict_demo import doctor

        return doctor.main(repo)
    if args.command == "run":
        from verdict_demo import run

        only = tuple(s.strip() for s in args.only.split(",") if s.strip())
        return run.main(
            run.Options(
                repo, _truthy(args.fresh), _truthy(args.interactive), only, _truthy(args.verbose)
            )
        )
    if args.command == "live":
        from verdict_demo import live

        return live.main(
            live.LiveOptions(repo, _truthy(args.interactive), args.slots, _truthy(args.dry_run))
        )
    if args.command == "warm":
        from verdict_demo import warm

        return warm.main(repo, args.slots)
    from verdict_demo import scrub, tasks

    if args.command == "results":
        return tasks.results(repo, args.check)
    if args.command == "eval-full":
        return tasks.eval_full(repo, _truthy(args.yes))
    if args.command == "down":
        return tasks.demo_down(repo)
    if args.command == "scrub-check":
        return scrub.main_check(repo, args.paths)
    return scrub.main_redact(repo, args.paths)


if __name__ == "__main__":
    sys.exit(main())
