"""CLI: python -m verdict_eval {run,budget,report,validate} ...

run       --systems verdict,baseline --split heldout --n 5 [--families ...] [--variants ...]
          [--resume] [--dry-run] [--fixtures] [--sie off] [--seed N] [--results-dir DIR]
          [--model-route claude_code|api] [--ignore-plan-limits]
          [--shard eval/shards/heldout-2.json:B]
budget    --split heldout --n 5 --systems verdict,baseline [--model-route ...]
plan-shards --split heldout --machines 2 --seed 20261207 --out eval/shards/heldout-2.json
machine-manifest [--split heldout] [--shard FILE]   print this machine's manifest (JSON)
prereg-lock --shard FILE      write prereg.lock.json (hashes of the files that fix the design)
check-machines DIR DIR...     the machines' manifests must match (CPU/RAM only warn)
merge DIR DIR... --out DIR [--allow-missing]
combine-arms HEADLINE_DIR SIE_OFF_DIR --out DIR   both arms' rows into DIR/raw/ (as v1)
pack DIR [--runs-dir runs] [--out DIR]    unpack TARBALL [--dest .]
report    [--results-dir DIR] [--allow-oracle]
compare-sets [--v1 results] [--v2 results/v2] [--out results/heldout-v2.md]
          $HELDOUT_SET=v2 points run/report/budget/prereg-lock at the second held-out set
          (faults/heldout_sets.py): results/v2/, prereg-v2.lock.json, PREREGISTRATION-v2.md.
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
    on_plan_route,
    plan_fit,
    plan_totals,
    reduction_options,
)
from verdict_eval.claude_route import ROUTES, route_settings
from verdict_eval.config import (
    DEFAULT_CONFIG,
    REPO_ROOT,
    ConfigError,
    default_results_dir,
    heldout_set,
    load_config,
    prices_ready,
    tier1_settings,
    with_overrides,
)
from verdict_eval.fixmatch import KNOWN_CLASSES
from verdict_eval.machine import check_lock, collect_manifest, write_manifest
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
    demand = b.plan_usd if on_plan_route(cfg) else b.usd  # API routes: Holmes uses the credits
    print(format_plan_fit(plan_fit(cfg, demand, b.hours)))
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
    results = Path(args.results_dir) if args.results_dir else default_results_dir(cfg)
    if args.split == "heldout" and not args.fixtures:
        problem = results_dir_problem(results)
        if problem:
            print(f"held-out run refused: {problem}", file=sys.stderr)
            return 2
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
    config_path = Path(args.config) if args.config else DEFAULT_CONFIG
    shard, shard_path = None, None
    if args.shard:
        try:
            shard, shard_path, machines = _load_run_shard(args, variants, int(seed))
        except ConfigError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if results.name != f"machine-{shard.machine}":
            results = results / f"machine-{shard.machine}"
        max_usd = max_usd / machines  # each machine gets its share of MAX_USD
    if not args.fixtures and args.split == "heldout":
        problems = check_lock(config_path, shard_path)
        if problems:
            print(
                "held-out run refused: the design changed since pre-registration", file=sys.stderr
            )
            for msg in problems:
                print(f"  ! {msg}", file=sys.stderr)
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
    plan = runner.load_or_create_plan(
        variants, systems, args.n, int(seed), resume=args.resume, shard=shard
    )

    def manifest() -> dict:
        return collect_manifest(
            cfg,
            split=args.split,
            config_path=config_path,
            shard_path=shard_path,
            live=not args.fixtures,
        )

    start = manifest()
    write_manifest(results, "start", start)
    if not args.fixtures and args.split == "heldout" and start.get("heldout_check") != "ok":
        print(
            f"held-out check failed on this machine: {start.get('heldout_check')} "
            "(run `make heldout-verify`)",
            file=sys.stderr,
        )
        return 2
    try:
        rows = runner.run(plan)
    finally:
        try:
            write_manifest(results, "end", manifest())
        except Exception as exc:  # never hide the run's own error; check-machines will flag it
            print(f"could not write the end manifest: {exc}", file=sys.stderr)
    print(
        f"finished {len(rows)} runs; frontier spend ${runner.spent_usd():.2f} (API list-price "
        f"equivalent); results in {results}"
    )
    return 0


def _load_run_shard(args: argparse.Namespace, variants: list, seed: int) -> tuple:
    from verdict_eval.runner import Shard
    from verdict_eval.shards import (
        check_shard_matches,
        load_shard,
        parse_shard_arg,
        shard_sha256,
        shard_variants,
    )

    path, machine = parse_shard_arg(args.shard)
    plan = load_shard(path)
    problems = check_shard_matches(
        plan, split=args.split, seed=seed, variant_ids={v.id for v in variants}
    )
    if args.split == "heldout":
        problems += _pinned_design(plan, _systems(args.systems, args.sie), int(args.n))
    if problems:
        raise ConfigError("shard plan does not match this run:\n  " + "\n  ".join(problems))
    shard = Shard(machine, frozenset(shard_variants(plan, machine)), shard_sha256(path))
    return shard, path, len(plan["machines"])


HEADLINE_SYSTEMS = {"verdict", "baseline"}
ABLATION_SYSTEMS = {"verdict_sie_off"}


def _pinned_design(plan: dict, systems: list[str], n: int) -> list[str]:
    """A held-out shard run is the headline (Verdict + baseline, N = n_repeats) or the
    ablation (Verdict with SIE off, N = n_repeats_ablation), exactly as pre-registered."""
    if set(systems) == HEADLINE_SYSTEMS:
        want = int(plan["n_repeats"])
    elif set(systems) == ABLATION_SYSTEMS:
        want = int(plan["n_repeats_ablation"])
    else:
        return [
            f"held-out systems must be {sorted(HEADLINE_SYSTEMS)} or "
            f"{sorted(ABLATION_SYSTEMS)} (--sie off), not {sorted(systems)}"
        ]
    return [] if n == want else [f"--n {n} differs from the pre-registered N={want}"]


def cmd_plan_shards(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.fixture_platform import FixturePlatform
    from verdict_eval.platform import LivePlatform
    from verdict_eval.shards import plan_shards, write_plan

    platform = FixturePlatform(Path(tempfile.mkdtemp())) if args.fixtures else LivePlatform(cfg)
    variants = platform.list_variants(args.split)
    if not variants:
        print(f"no {args.split} variants found (held-out files on this machine?)", file=sys.stderr)
        return 2
    seed = args.seed if args.seed is not None else cfg["eval"]["run_order_seed"]
    weights = [float(w) for w in args.weights.split(",")] if args.weights else None
    family_map = None
    if args.family_map:
        import json

        family_map = json.loads(Path(args.family_map).read_text())
    machines = args.machines
    if machines is None:
        machines = len(family_map["machines"]) if family_map else 2
    try:
        plan = plan_shards(
            variants, machines, int(seed), cfg, args.split,
            whole_families=args.by_family, family_map=family_map, weights=weights,
        )  # fmt: skip
    except ValueError as exc:
        print(f"plan-shards: {exc}", file=sys.stderr)
        return 2
    write_plan(plan, Path(args.out))
    for m in plan["machines"]:
        print(
            f"machine {m}: {len(plan['assignment'][m])} variants, "
            f"~{plan['expected_hours'][m]:.1f} h"
        )
    print(f"wrote {args.out}")
    return 0


def cmd_machine_manifest(args: argparse.Namespace, cfg: dict) -> int:
    import json

    shard_path = Path(args.shard.rpartition(":")[0] or args.shard) if args.shard else None
    m = collect_manifest(cfg, split=args.split, shard_path=shard_path)
    print(json.dumps(m, indent=2, sort_keys=True))
    return 0


def cmd_prereg_lock(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.machine import LOCK_FILE, write_lock

    config_path = Path(args.config) if args.config else DEFAULT_CONFIG
    data = write_lock(config_path, Path(args.shard) if args.shard else None)
    print(f"wrote {LOCK_FILE}: " + ", ".join(f"{k}={str(v)[:12]}" for k, v in data.items()))
    return 0


def cmd_check_machines(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.machines import MachinesError, check_machines

    try:
        errors, warnings = check_machines([Path(d) for d in args.dirs], tuple(args.accept))
    except MachinesError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    for w in warnings:
        print(f"  warning: {w}")
    for e in errors:
        print(f"  ! {e}")
    print("machines equivalent" if not errors else f"{len(errors)} difference(s): do not merge")
    return 0 if not errors else 1


def cmd_merge(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.machines import MachinesError, merge

    try:
        info = merge(
            [Path(d) for d in args.dirs],
            Path(args.out),
            allow_missing=args.allow_missing,
            accept=tuple(args.accept),
        )
    except MachinesError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"merged {info['rows']} rows from machines {info['machines']} into {args.out}; "
        f"{info['missing']} planned runs missing, {info['excluded_only']} with only excluded "
        "attempts (both listed in missing.json)"
    )
    return 0


def cmd_combine_arms(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.machines import MachinesError, combine_arms

    try:
        info = combine_arms(Path(args.headline), Path(args.ablation), Path(args.out))
    except MachinesError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"combined {info['headline_rows']} headline and {info['ablation_rows']} SIE-off rows "
        f"into {args.out}/raw/"
    )
    return 0


def cmd_pack(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.claude_route import read_api_key
    from verdict_eval.machines import MachinesError, pack

    secrets = []
    try:
        secrets.append(read_api_key(cfg, REPO_ROOT))
    except ConfigError:
        print("warning: no API key file here; the pack isn't scanned for the key", file=sys.stderr)
    token_env = str(route_settings(cfg).get("oauth_token_env") or "CLAUDE_CODE_OAUTH_TOKEN")
    for name in sorted({token_env, "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"}):
        if os.environ.get(name):
            secrets.append(os.environ[name])
    runs_dir = Path(args.runs_dir) if args.runs_dir else REPO_ROOT / cfg["paths"]["runs_dir"]
    try:
        out = pack(Path(args.dir), runs_dir, Path(args.out), tuple(secrets))
    except MachinesError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"wrote {out} and {out}.sha256")
    return 0


def cmd_unpack(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.machines import MachinesError, unpack

    try:
        names = unpack(Path(args.tarball), Path(args.dest))
    except MachinesError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"unpacked {len(names)} files into {args.dest} (hashes checked)")
    return 0


def cmd_report(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.report import build_report

    results = Path(args.results_dir) if args.results_dir else default_results_dir(cfg)
    rows = _compat.read_jsonl(results / "raw" / "runs.jsonl")
    if not rows:
        print(f"no runs in {results / 'raw' / 'runs.jsonl'}", file=sys.stderr)
        return 2
    summary = build_report(rows, cfg, results, allow_oracle=args.allow_oracle)
    print(f"wrote {results}/summary.md ({summary['n_scored']} scored runs)")
    return 0


def results_dir_problem(results: Path) -> str | None:
    """A held-out run writes only into its own set's results folder: v2 runs inside results/v2/,
    v1 runs never inside another set's folder. Keeps v1's published raw data byte-identical."""
    from faults import heldout_sets

    hs = heldout_set()
    target = Path(results).resolve()

    def inside(rel: str) -> bool:
        return target.is_relative_to((REPO_ROOT / rel).resolve())

    if not hs.is_default and not inside(hs.results):
        return f"{results} is outside {hs.results}/, the results folder of HELDOUT_SET={hs.name}"
    for other in heldout_sets.SETS.values():
        if other.name != hs.name and not other.is_default and inside(other.results):
            return f"{results} belongs to HELDOUT_SET={other.name}, but {hs.name} is selected"
    return None


def cmd_compare_sets(args: argparse.Namespace, cfg: dict) -> int:
    from verdict_eval.compare_sets import write_comparison

    out = Path(args.out)
    write_comparison(Path(args.v1), Path(args.v2), out, cfg)
    print(f"wrote {out}")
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
    problems += kubeconfig_problems(cfg, REPO_ROOT)
    try:
        _, sha = render_prompt(cfg)
        print(f"baseline prompt sha256 {sha}")
    except (OSError, KeyError, ConfigError) as exc:
        problems.append(f"baseline prompt cannot be rendered: {exc}")
    problems += _mcp_problems(cfg)
    for p in problems:
        print(f"  ! {p}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


def _mcp_problems(cfg: dict) -> list[str]:
    """The baseline's read tools: the sdk loop binds verdict-read's functions; the claude_code
    and api routes launch the verdict-read server from .mcp.json, so that entry must exist.
    Built with placeholder run ids, as a run would build it (nothing is written)."""
    try:
        if route_settings(cfg)["route"] == "sdk":
            from verdict_eval.baseline.tools import observability_from_mcp_read

            observability_from_mcp_read()
        else:
            from verdict_eval.claude_route import mcp_config_for
            from verdict_eval.config import repo_path

            mcp_config_for(
                repo_path(cfg, "mcp_config"),
                root=REPO_ROOT,
                runlog=REPO_ROOT / "results" / "validate-runlog.jsonl",
                run_id="run-validate",
                incident_id=None,
                tier="baseline",
                environ={},
                reader_kubeconfig=cfg.get("paths", {}).get(
                    "reader_kubeconfig", ".secrets/reader.kubeconfig"
                ),
            )
    except (RuntimeError, ConfigError) as exc:
        return [str(exc)]
    return []


KUBECONFIG_KEYS = ("patcher_kubeconfig", "baseline_kubeconfig", "reader_kubeconfig")
KUBECONFIG_MAX_AGE_H = 2  # tokens last 24 h and one machine's eval about 22 h


def kubeconfig_problems(cfg: dict, root: Path, now: float | None = None) -> list[str]:
    """The service-account kubeconfigs both systems and verdict-read use must exist and be
    fresh: `make kubeconfigs` writes 24-hour tokens, and verdict-read refuses to start
    without the reader's (every run would then end as mcp_unavailable)."""
    import time

    now = time.time() if now is None else now
    out = []
    for key in KUBECONFIG_KEYS:
        path = root / cfg["paths"].get(key, f".secrets/{key.split('_')[0]}.kubeconfig")
        if not path.is_file():
            out.append(f"{path.relative_to(root)} is missing: run `make kubeconfigs`")
        elif now - path.stat().st_mtime > KUBECONFIG_MAX_AGE_H * 3600:
            age = (now - path.stat().st_mtime) / 3600
            out.append(
                f"{path.relative_to(root)} is {age:.0f} h old; its token lasts 24 h: run "
                "`make kubeconfigs` right before a long run"
            )
    return out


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
                "--shard",
                help="FILE:MACHINE from plan-shards: run only that machine's variants, in the "
                "pre-registered order; results go to <results-dir>/machine-<MACHINE>",
            )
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
    cs = sub.add_parser("compare-sets", help="v1 vs v2 held-out side by side")
    cs.add_argument("--v1", default=str(REPO_ROOT / "results"))
    cs.add_argument("--v2", default=str(REPO_ROOT / "results" / "v2"))
    cs.add_argument("--out", default=str(REPO_ROOT / "results" / "heldout-v2.md"))
    sub.add_parser("validate")
    ps = sub.add_parser("plan-shards")
    ps.add_argument("--split", default="heldout", choices=["train", "heldout"])
    ps.add_argument("--machines", type=int, default=None, help="default 2, or the family map's")
    ps.add_argument(
        "--family-map",
        help="JSON {machines: [names], families: {family: name}, weights: {name: speed}}: "
        "each family on the named machine (eval/shards/family-map-7.json)",
    )
    ps.add_argument("--seed", type=int)
    ps.add_argument(
        "--weights",
        help="comma-separated relative speed per machine, measured (e.g. 1,0.85,0.85 for three "
        "cluster slots on one laptop); slower machines get less load",
    )
    ps.add_argument("--out", required=True)
    ps.add_argument("--fixtures", action="store_true", help="plan the recorded fixture variants")
    ps.add_argument(
        "--by-family",
        action="store_true",
        help="keep every variant of a family on one machine (fault timing differs by machine)",
    )
    mm = sub.add_parser("machine-manifest")
    mm.add_argument("--split", default="heldout", choices=["train", "heldout"])
    mm.add_argument("--shard")
    pl = sub.add_parser("prereg-lock")
    pl.add_argument("--shard", help="the shard plan file to pre-register")
    accept_help = (
        "a must-match field whose difference is a documented deviation (warn, don't fail); "
        "repeatable, e.g. --accept prereg_sha256 after a Deviations entry and re-lock"
    )
    cm = sub.add_parser("check-machines")
    cm.add_argument("dirs", nargs="+")
    cm.add_argument("--accept", action="append", default=[], help=accept_help)
    mg = sub.add_parser("merge")
    mg.add_argument("dirs", nargs="+")
    mg.add_argument("--accept", action="append", default=[], help=accept_help)
    mg.add_argument("--out", required=True)
    mg.add_argument("--allow-missing", action="store_true")
    ca = sub.add_parser("combine-arms", help="headline + SIE-off rows into one raw/ for report")
    ca.add_argument("headline")
    ca.add_argument("ablation")
    ca.add_argument("--out", required=True)
    pk = sub.add_parser("pack")
    pk.add_argument("dir")
    pk.add_argument("--runs-dir")
    pk.add_argument("--out", default=".")
    up = sub.add_parser("unpack")
    up.add_argument("tarball")
    up.add_argument("--dest", default=".")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if getattr(args, "n", 0) is None:
        args.n = int(cfg["eval"]["n_repeats"])
    if getattr(args, "model_route", None):
        cfg = with_overrides(cfg, {"model_route.route": args.model_route})
    commands = {
        "run": cmd_run,
        "budget": cmd_budget,
        "report": cmd_report,
        "compare-sets": cmd_compare_sets,
        "validate": cmd_validate,
        "plan-shards": cmd_plan_shards,
        "machine-manifest": cmd_machine_manifest,
        "prereg-lock": cmd_prereg_lock,
        "check-machines": cmd_check_machines,
        "merge": cmd_merge,
        "combine-arms": cmd_combine_arms,
        "pack": cmd_pack,
        "unpack": cmd_unpack,
    }
    return commands[args.cmd](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
