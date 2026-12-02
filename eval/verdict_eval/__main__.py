"""CLI: python -m verdict_eval {run,budget,report,validate} ...

run       --systems verdict,baseline --split heldout --n 5 [--families ...] [--variants ...]
          [--resume] [--dry-run] [--fixtures] [--sie off] [--seed N] [--results-dir DIR]
          [--model-route claude_code|api] [--ignore-plan-limits]
budget    --split heldout --n 5 --systems verdict,baseline [--model-route ...]
report    [--results-dir DIR] [--allow-oracle]
validate  checks prices, ground-truth fix classes and the baseline prompt before a real run
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
from collections import Counter
from pathlib import Path

from verdict_eval import _compat
from verdict_eval.budget import (
    estimate,
    format_options,
    format_plan_fit,
    plan_fit,
    plan_totals,
    reduction_options,
)
from verdict_eval.claude_route import ROUTES, route_settings
from verdict_eval.config import (
    REPO_ROOT,
    ConfigError,
    load_config,
    prices_ready,
    tier1_settings,
    with_overrides,
)
from verdict_eval.fixmatch import KNOWN_CLASSES
from verdict_eval.models import Variant


def _systems(arg: str, sie: str) -> list[str]:
    systems = [s.strip() for s in arg.split(",") if s.strip()]
    if sie == "off":
        systems = ["verdict_sie_off" if s == "verdict" else s for s in systems]
    return systems


def _select(variants: list[Variant], families: str | None, ids: str | None) -> list[Variant]:
    if families:
        keep = set(families.split(","))
        variants = [v for v in variants if v.family in keep]
    if ids:
        keep = set(ids.split(","))
        variants = [v for v in variants if v.id in keep]
    return variants


def _variants_per_family(variants: list[Variant], cfg: dict) -> dict[str, int]:
    if variants:
        return dict(Counter(v.family for v in variants))
    est = cfg["suite_estimate"]
    return {f: int(est["heldout_per_family"]) for f in cfg["families"]}


def cmd_budget(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.platform import LivePlatform

    variants = _select(LivePlatform(cfg).list_variants(args.split), args.families, args.variants)
    vpf = _variants_per_family(variants, cfg)
    source = "faults/ suite" if variants else "config suite_estimate (faults/ not available yet)"
    systems = _systems(args.systems, args.sie)
    b = estimate(cfg, vpf, systems, args.n)
    print(
        f"{sum(vpf.values())} {args.split} variants ({source}) x {len(systems)} systems x "
        f"N={args.n} = {b.runs} runs"
    )
    print(
        f"expected {b.hours:.1f} h (worst case {b.worst_case_hours:.1f} h); "
        + ", ".join(f"{s} {h:.1f} h" for s, h in b.per_system_hours.items())
    )
    print(
        "frontier cost (API list-price equivalent): "
        + ("UNKNOWN (prices are null in config.yaml)" if b.usd is None else f"${b.usd:,.2f}")
    )
    for w in b.warnings:
        print(f"  ! {w}")
    print(f"model route: {route_settings(cfg)['route']}")
    print(format_plan_fit(plan_fit(cfg, b.usd, b.hours)))
    print("\nReduction options (cumulative, in the spec's order):\n")
    print(format_options(reduction_options(cfg, vpf, systems, args.n)))
    return 0


def _sigterm_as_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt  # same path as Ctrl-C: finish the current run's cleanup, then stop


def cmd_run(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.fixture_platform import FixturePlatform
    from verdict_eval.platform import LivePlatform
    from verdict_eval.runner import Runner, check_systems
    from verdict_eval.sut import StubRandom

    systems = _systems(args.systems, args.sie)
    if args.approval_policy:
        cfg = with_overrides(cfg, {"eval.approval_policy": args.approval_policy})
    seed = args.seed if args.seed is not None else cfg["eval"]["run_order_seed"]
    if seed is None:
        print(
            "run_order_seed is not set in config.yaml (set it at pre-registration) or pass --seed",
            file=sys.stderr,
        )
        return 2
    max_usd = float(os.environ.get("MAX_USD", cfg["eval"]["max_usd"]))
    if args.dry_run:
        tmp = Path(tempfile.mkdtemp(prefix="verdict-eval-dry-"))
        platform = FixturePlatform(tmp / "runs")
        runner = Runner(
            cfg,
            platform,
            tmp / "results",
            tmp / "runs",
            sut_factory=lambda name: StubRandom(name),
            max_usd=float("inf"),
            check_prices=False,
        )
        variants = _select(platform.list_variants(args.split), args.families, args.variants)
        plan = runner.load_or_create_plan(variants, systems, 1, int(seed), resume=False)
        rows = runner.run(plan)
        print(
            f"\ndry run: {len(rows)} fixture runs through every step with stubs "
            f"(no cluster, no API); outputs in {tmp}\n"
        )
        args.n = args.n or int(cfg["eval"]["n_repeats"])
        return cmd_budget(args, cfg)
    results = (
        Path(args.results_dir) if args.results_dir else REPO_ROOT / cfg["paths"]["results_dir"]
    )
    if "stub_oracle" in systems:
        results = REPO_ROOT / cfg["paths"]["oracle_results_dir"]
    check_systems(systems, results, REPO_ROOT / cfg["paths"]["oracle_results_dir"])
    runs_dir = Path(args.runs_dir) if args.runs_dir else REPO_ROOT / cfg["paths"]["runs_dir"]
    if args.fixtures:
        platform = FixturePlatform(runs_dir)
    else:
        platform = LivePlatform(cfg)
    variants = _select(platform.list_variants(args.split), args.families, args.variants)
    if not variants:
        print(f"no {args.split} variants found", file=sys.stderr)
        return 2
    if not args.fixtures:
        runs = [(s, v.family) for v in variants for s in systems for _ in range(args.n)]
        fit = plan_fit(cfg, *plan_totals(cfg, runs))
        print(format_plan_fit(fit))
        if fit.status in ("exceeds_weekly", "exceeds") and not args.ignore_plan_limits:
            print(
                "the plan needs more than the usable API credits or a week of the plan's "
                "limit; cut runs, add credit, or pass --ignore-plan-limits",
                file=sys.stderr,
            )
            return 2
    runner = Runner(cfg, platform, results, runs_dir, max_usd=max_usd)
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    plan = runner.load_or_create_plan(variants, systems, args.n, int(seed), resume=args.resume)
    rows = runner.run(plan)
    print(
        f"finished {len(rows)} runs; frontier spend ${runner.spent_usd():.2f} (API list-price "
        f"equivalent); results in {results}"
    )
    return 0


def cmd_report(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.report import build_report

    results = (
        Path(args.results_dir) if args.results_dir else REPO_ROOT / cfg["paths"]["results_dir"]
    )
    rows = _compat.read_jsonl(results / "raw" / "runs.jsonl")
    if not rows:
        print(f"no runs in {results / 'raw' / 'runs.jsonl'}", file=sys.stderr)
        return 2
    summary = build_report(rows, cfg, results, allow_oracle=args.allow_oracle)
    print(f"wrote {results}/summary.md ({summary['n_scored']} scored runs)")
    return 0


def cmd_validate(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.baseline.agent import render_prompt
    from verdict_eval.platform import LivePlatform

    problems = []
    model = tier1_settings(cfg)["model"]
    problems += prices_ready(cfg, [model])
    live = LivePlatform(cfg)
    for split in ("train", "heldout"):
        for v in live.list_variants(split):
            try:
                raw = live.ground_truth_raw(v.id)
            except FileNotFoundError as exc:
                problems.append(str(exc))
                continue
            classes = {f.get("class") for f in raw.get("acceptable_fixes") or []}
            unknown = sorted(str(c) for c in classes - KNOWN_CLASSES)
            if unknown:
                problems.append(f"{v.id}: no fix matcher for {unknown}")
    problems += _route_problems(cfg)
    try:
        _, sha = render_prompt(cfg)
        print(f"baseline prompt sha256 {sha}")
    except (OSError, KeyError, ConfigError) as exc:
        problems.append(f"baseline prompt cannot be rendered: {exc}")
    try:
        if route_settings(cfg)["route"] == "sdk":
            from verdict_eval.baseline.tools import observability_from_mcp_read

            observability_from_mcp_read()  # the sdk loop binds verdict-read's functions
        else:
            from verdict_eval.claude_route import mcp_config_for
            from verdict_eval.config import repo_path

            mcp_config_for(repo_path(cfg, "mcp_config"))  # the claude_code route uses the server
    except (RuntimeError, ConfigError) as exc:
        problems.append(str(exc))
    for p in problems:
        print(f"  ! {p}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


def _route_problems(cfg: dict) -> list[str]:
    """api/plan run `claude -p` (CLI needed); api and sdk need the key file; plan the token."""
    try:
        block = route_settings(cfg)
    except ConfigError as exc:
        return [str(exc)]
    import shutil
    import subprocess

    from verdict_eval.claude_route import CLAUDE_P_ROUTES, read_api_key

    out = []
    route = block["route"]
    if route in CLAUDE_P_ROUTES:
        exe = shutil.which(str(block.get("claude_bin") or "claude"))
        if not exe:
            out.append("`claude` is not on PATH (model_route.claude_bin)")
        else:
            ver = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30)
            print(f"claude: {ver.stdout.strip()} (tested: {block.get('claude_code_version')})")
    if route == "plan":
        token_env = str(block.get("oauth_token_env") or "CLAUDE_CODE_OAUTH_TOKEN")
        if not os.environ.get(token_env):
            out.append(f"{token_env} is not set (run `claude setup-token` on the Max plan)")
    else:
        try:
            read_api_key(cfg, REPO_ROOT)
        except ConfigError as exc:
            out.append(str(exc))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_eval")
    ap.add_argument("--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "budget"):
        p = sub.add_parser(name)
        p.add_argument("--systems", default="verdict,baseline")
        p.add_argument("--split", default="heldout", choices=["train", "heldout"])
        p.add_argument("--n", type=int, default=None)
        p.add_argument("--families")
        p.add_argument("--variants")
        p.add_argument("--sie", default="on", choices=["on", "off"])
        p.add_argument(
            "--model-route",
            choices=ROUTES,
            help="override model_route.route for both systems (api = API-key fallback;"
            " log the switch in PREREGISTRATION.md Deviations)",
        )
        if name == "run":
            p.add_argument(
                "--ignore-plan-limits",
                action="store_true",
                help="start even if the pre-flight says the plan exceeds a week of usage",
            )
            p.add_argument("--resume", action="store_true")
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--fixtures", action="store_true", help="replay recorded fixtures")
            p.add_argument("--seed", type=int)
            p.add_argument("--results-dir")
            p.add_argument("--runs-dir")
            p.add_argument(
                "--approval-policy",
                help="override eval.approval_policy for this run (recorded on every row;"
                " e.g. a human-approval policy for the interactive demo)",
            )
    rp = sub.add_parser("report")
    rp.add_argument("--results-dir")
    rp.add_argument("--allow-oracle", action="store_true")
    sub.add_parser("validate")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if getattr(args, "n", 0) is None:
        args.n = int(cfg["eval"]["n_repeats"])
    if getattr(args, "model_route", None):
        cfg = with_overrides(cfg, {"model_route.route": args.model_route})
    return {"run": cmd_run, "budget": cmd_budget, "report": cmd_report, "validate": cmd_validate}[
        args.cmd
    ](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
