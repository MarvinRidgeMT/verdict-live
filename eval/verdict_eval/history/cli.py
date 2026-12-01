"""python -m verdict_eval.history {plan,run,summary,validate,package}"""

from __future__ import annotations

import argparse
import logging
import math
import secrets
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

from verdict_common.cluster import EXIT_LOCK_TIMEOUT, ClusterContextError, ClusterLockTimeout

from .config import DEFAULT_BUDGET_H, HISTORY_DIR, SAMPLE_ID_PREFIX
from .guard import HeldOutAccessError, select_train_variants
from .package import history_fingerprint, package_history
from .plan import Plan, build_plan, describe
from .platform import NotWiredError, Platform, get_platform
from .report import human_bytes, load_validation, summary_markdown, write_reports
from .runner import RunAborted, RunContext, leave_clean, run_pending
from .store import HistoryStore
from .validate import validate_history

SIMULATED_DIR = Path("data/history-sim")

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_HELDOUT, EXIT_INTERRUPTED = 0, 1, 2, 3, 130


class UsageError(Exception):
    pass


def _echo(msg: str) -> None:
    print(msg, flush=True)


def _out_dir(args: argparse.Namespace) -> Path:
    if args.out is not None:
        out = Path(args.out)
    else:
        out = SIMULATED_DIR if getattr(args, "simulate", False) else HISTORY_DIR
    if getattr(args, "simulate", False) and _overlaps(out, HISTORY_DIR):
        raise UsageError(
            f"--simulate must not write into {HISTORY_DIR}; "
            "it would mix fake samples with real ones"
        )
    return out


def _overlaps(a: Path, b: Path) -> bool:
    ra, rb = a.resolve(), b.resolve()
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def _positive_hours(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"budget must be a positive number of hours, got {text}")
    return value


def _budget(args: argparse.Namespace) -> float:
    return DEFAULT_BUDGET_H if args.budget_h is None else args.budget_h


def _clock_and_sleep(platform: Platform) -> tuple[Callable[[], float], Callable[[float], None]]:
    clock = getattr(platform, "clock", None)
    sleep = getattr(platform, "sleep", None)
    if callable(clock) and callable(sleep):  # the simulated platform has a virtual clock
        return clock, sleep
    return time.time, time.sleep


def _new_plan(platform: Platform, variants, budget_h: float, seed: int | None) -> Plan:
    return build_plan(
        variants=variants,
        timing=platform.timing_estimate(),
        budget_h=budget_h,
        seed=seed if seed is not None else secrets.randbelow(2**31),
        new_id=platform.new_id,
        id_prefix=SAMPLE_ID_PREFIX,
    )


def cmd_plan(args: argparse.Namespace) -> int:
    platform = get_platform(args.simulate)
    variants = select_train_variants(platform.load_train_variants)
    plan = _new_plan(platform, variants, _budget(args), args.seed)
    _echo(describe(plan))
    return EXIT_OK


def _confirm(prompt: str) -> bool:
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _load_or_create_plan(
    args: argparse.Namespace, store: HistoryStore, platform: Platform, variants
) -> Plan | None:
    if args.resume:
        if not store.has_plan():
            raise UsageError(f"nothing to resume: no plan at {store.plan_path}")
        if args.budget_h is not None or args.seed is not None:
            _echo("note: --budget-h/--seed are ignored with --resume; the saved plan is used")
        return store.read_plan()
    if store.has_plan():
        raise UsageError(
            f"{store.plan_path} exists. Use --resume to continue it, "
            f"or move {store.root} away to start over."
        )
    plan = _new_plan(platform, variants, _budget(args), args.seed)
    _echo(describe(plan))
    if not args.yes and not _confirm(
        "Start this run? It holds the cluster lock for long stretches."
    ):
        _echo("Not started.")
        return None
    store.write_plan(plan)
    return plan


def cmd_run(args: argparse.Namespace) -> int:
    platform = get_platform(args.simulate)
    store = HistoryStore(_out_dir(args))
    variants = select_train_variants(platform.load_train_variants)
    plan = _load_or_create_plan(args, store, platform, variants)
    if plan is None:
        return EXIT_OK

    done = store.done_ids()
    pending = [s for s in plan.specs if s.sample_id not in done]
    store.discard(s.sample_id for s in pending)
    store.compact_labels(done)
    _echo(f"{len(done)} done, {len(pending)} to go -> {store.root}")

    clock, sleep = _clock_and_sleep(platform)
    variants_by_id = {v.variant_id: v for v in variants}
    run_id = platform.new_id("run")
    ctx = RunContext(platform, store, plan, run_id, variants_by_id, clock, sleep, _echo)
    _echo(f"run id {run_id}")
    code = EXIT_OK
    try:
        run_pending(ctx, pending)
    except RunAborted as exc:
        _echo(f"ABORTED: {exc}")
        code = EXIT_FAILED
    except KeyboardInterrupt:
        _echo("Interrupted. Finished samples are kept; rerun with --resume.")
        code = EXIT_INTERRUPTED
    finally:
        # Always try to leave the cluster clean, even after Ctrl-C or a fatal error.
        # A second Ctrl-C here skips it.
        try:
            clean_ok, clean_msg = leave_clean(ctx)
        except KeyboardInterrupt:
            clean_ok, clean_msg = False, "skipped (interrupted again)"
        _echo(f"baseline_health after run: {clean_msg}")
    if code == EXIT_INTERRUPTED:
        return code
    report = validate_history(store, platform, ctx.variants.keys())
    for line in report.lines():
        _echo(line)
    summary = write_reports(store, report.to_json(), date.today())
    _echo(
        f"{summary['ok']} ok, {summary['failed']} failed, "
        f"{human_bytes(summary['disk_bytes'])} on disk"
    )
    if not (clean_ok and report.passed):
        code = EXIT_FAILED
    return code


def cmd_validate(args: argparse.Namespace) -> int:
    platform = get_platform(args.simulate)
    store = HistoryStore(_out_dir(args))
    variants = select_train_variants(platform.load_train_variants)
    report = validate_history(store, platform, (v.variant_id for v in variants))
    for line in report.lines():
        _echo(line)
    write_reports(store, report.to_json(), date.today())
    return EXIT_OK if report.passed else EXIT_FAILED


def cmd_summary(args: argparse.Namespace) -> int:
    store = HistoryStore(_out_dir(args))
    if not store.root.exists():
        raise UsageError(f"no history at {store.root}")
    summary = write_reports(store, load_validation(store), date.today())
    _echo(summary_markdown(summary))
    return EXIT_OK


def cmd_package(args: argparse.Namespace) -> int:
    root = _out_dir(args)
    validation = load_validation(HistoryStore(root)) or {}
    if not args.force:
        if not validation.get("passed"):
            raise UsageError(
                f"validation has not passed for {root} (run `validate` first, or use --force)"
            )
        if validation.get("fingerprint") != history_fingerprint(root):
            raise UsageError(
                f"{root} changed since it was validated (run `validate` again, or use --force)"
            )
    expected = None if args.force else validation.get("fingerprint")
    out = package_history(root, Path(args.dest), date.today(), expect_fingerprint=expected)
    _echo(f"{out} ({human_bytes(out.stat().st_size)})")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m verdict_eval.history", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, *, simulate: bool = True) -> None:
        p.add_argument(
            "--out",
            help=f"history directory (default {HISTORY_DIR}, or {SIMULATED_DIR} with --simulate)",
        )
        if simulate:
            p.add_argument(
                "--simulate", action="store_true", help="use the in-memory simulated platform"
            )

    p = sub.add_parser("plan", help="print the plan: variants x K + healthy = total, ETA")
    p.add_argument(
        "--budget-h",
        type=_positive_hours,
        default=None,
        help=f"time budget in hours (default {DEFAULT_BUDGET_H})",
    )
    p.add_argument("--seed", type=int, default=None)
    common(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="generate the history (asks before starting unless --yes)")
    p.add_argument(
        "--budget-h",
        type=_positive_hours,
        default=None,
        help=f"time budget in hours (default {DEFAULT_BUDGET_H})",
    )
    p.add_argument("--seed", type=int, default=None)
    p.add_argument(
        "--resume",
        action="store_true",
        help="continue the saved plan; finished samples are skipped",
    )
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    common(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("validate", help="schema, leak, consistency and balance checks")
    common(p)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("summary", help="counts per family and label, failures, time, disk size")
    common(p)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("package", help="write history-<date>.tar.zst")
    p.add_argument("--dest", default=".", help="directory for the archive (default: current)")
    p.add_argument("--force", action="store_true", help="package even if validation did not pass")
    common(p)
    p.set_defaults(func=cmd_package)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except HeldOutAccessError as exc:
        print(f"error: HELD-OUT GUARD: {exc}", file=sys.stderr)
        return EXIT_HELDOUT
    except ClusterContextError as exc:
        print(f"error: wrong kube context: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except ClusterLockTimeout as exc:
        print(f"error: {exc}. Finished samples are kept; rerun with --resume.", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    except (
        UsageError,
        NotWiredError,
        FileExistsError,
        FileNotFoundError,
        ValueError,
        RuntimeError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
