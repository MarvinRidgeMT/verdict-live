"""CLI: python -m verify {run, snapshot, undo, resync, apply-and-check, contracts}.

Exit codes: 0 success (verified / passed / undone to the pre-fix state); 1 the thing ran
but did not succeed (verify failed, fix reverted, undo incomplete); 2 refused or bad
usage (unknown contract, malformed id, patch rejected, commit from another incident).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from verify import config

EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2


def _common(p: argparse.ArgumentParser, *, contract: bool = True) -> None:
    if contract:
        p.add_argument("--contract", required=True, help="contract id (python -m verify contracts)")
    p.add_argument("--incident", required=True, help="opaque incident id, e.g. inc-0123456789ab")
    p.add_argument(
        "--targets", nargs="*", default=[], help="Kind/namespace/name or deployment names"
    )
    p.add_argument(
        "--window",
        type=float,
        default=config.DEFAULT_WINDOW_S,
        help="seconds every check must hold continuously (default 120)",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=config.DEFAULT_TIMEOUT_S,
        help="give up after this many seconds (default 600)",
    )
    p.add_argument("--poll", type=float, default=config.DEFAULT_POLL_S, help="poll interval")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m verify",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="poll a contract until it holds for the window")
    _common(p)
    p.add_argument("--snapshot", type=Path, help="pre-injection snapshot (default runs/<id>/)")
    p.add_argument("--out", type=Path, help="default runs/<incident>/verify.json")

    p = sub.add_parser("snapshot", help="record a healthy-baseline snapshot")
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("undo", help="revert an incident's fix commit, back to pre-fix state")
    p.add_argument("--commit", required=True)
    p.add_argument("--incident", required=True)
    p.add_argument("--settle-window", type=float, default=30)
    p.add_argument("--settle-timeout", type=float, default=300)

    p = sub.add_parser("resync", help="re-apply Git HEAD over drift, then verify")
    _common(p, contract=False)
    p.add_argument("--contract", help="contract to verify with (default: drift check only)")
    p.add_argument(
        "--as", dest="identity", default="patcher", choices=["patcher", "baseline", "admin"]
    )

    p = sub.add_parser("apply-and-check", help="commit, apply, verify; revert on failure")
    _common(p)
    p.add_argument("--patch", type=Path, required=True, help="unified diff against the repo")
    p.add_argument("--as", dest="identity", default="patcher", choices=["patcher", "baseline"])
    p.add_argument("--message", help="commit subject (default: 'verdict: apply fix for <id>')")

    sub.add_parser("contracts", help="list contracts and their checks")
    return parser


def _print(doc: dict) -> None:
    print(json.dumps(doc, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    import verify
    from verify.contracts import ContractError
    from verify.rollback import UndoRefused

    try:
        return _dispatch(args, verify)
    except (ContractError, UndoRefused, ValueError) as exc:
        print(f"verify: refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED


def _dispatch(args: argparse.Namespace, verify) -> int:  # noqa: ANN001
    if args.command == "contracts":
        from verify.contracts import load_contracts

        for c in load_contracts().values():
            print(f"{c.id}: {c.description}")
            for s in c.checks:
                print(f"    {s.label}{' (end)' if s.mode == 'end' else ''}")
        return EXIT_OK
    if args.command == "snapshot":
        snap = verify.write_snapshot(args.out)
        print(
            f"wrote {args.out} ({len(snap['restarts'])} containers, "
            f"{len(snap['error_ratio'])} traced services)"
        )
        return EXIT_OK
    if args.command == "run":
        r = verify.run(
            args.contract,
            args.incident,
            tuple(args.targets),
            args.window,
            args.timeout,
            poll_s=args.poll,
            snapshot=args.snapshot,
            out=args.out,
        )
        _print(
            {"pass": r.passed, "failed_checks": r.failed_checks, "reason": r.reason, "path": r.path}
        )
        return EXIT_OK if r.passed else EXIT_FAILED
    if args.command == "undo":
        u = verify.undo(
            args.commit,
            args.incident,
            settle_window_s=args.settle_window,
            settle_timeout_s=args.settle_timeout,
        )
        _print(u.to_json() | {"path": u.path})
        return EXIT_OK if u.reverted and u.back_to_prefix_state else EXIT_FAILED
    if args.command == "resync":
        s = verify.resync(
            args.incident,
            args.identity,
            tuple(args.targets),
            args.contract,
            window_s=args.window,
            timeout_s=args.timeout,
            poll_s=args.poll,
        )
        _print(s.to_json() | {"path": s.path})
        return EXIT_OK if s.passed else EXIT_FAILED
    if args.command == "apply-and-check":
        a = verify.apply_and_check(
            args.patch,
            args.contract,
            args.incident,
            args.identity,
            tuple(args.targets),
            args.window,
            args.timeout,
            message=args.message,
            poll_s=args.poll,
        )
        _print(a.to_json() | {"path": a.path})
        if a.outcome == "rejected":
            return EXIT_REFUSED
        return EXIT_OK if a.outcome == "verified" else EXIT_FAILED
    raise AssertionError(args.command)


if __name__ == "__main__":
    sys.exit(main())
