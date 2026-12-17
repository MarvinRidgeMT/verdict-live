"""Tighter Tier 1 conformal sets from more TRAIN runs: estimate, plan, run, refit.

The frozen Tier 1 calibration (`evidence/calibration/conformal.json`, cited in the
pre-registration) is LAC at alpha 0.25 on n = 38 train runs. With so few runs the finite-sample
rank ceil((n+1)(1-alpha)) = 30 sits at the 0.789 empirical quantile, not 0.75, and the quantile
level q_hat lands on jitters by about +/-0.07. More train runs shrink both; they do not change
what Tier 1's scores can separate. This module never writes the frozen file.

    # free, offline: finite-sample math (and, with --runs/--labels, a bootstrap on real scores)
    uv run python -m verdict_eval.conformal_more estimate [--runs R --labels L]
    # dry run: N more train runs -> schedule, SIE call count and cost; refuses past SIE_MAX_USD
    uv run python -m verdict_eval.conformal_more plan --n 114 --out .cache/conformal-more-history/x
    # live (cluster + claude + SIE): run the schedule through tier1_gate, one run at a time
    uv run python -m verdict_eval.conformal_more run --out .cache/conformal-more-history/x
    # pool with the frozen batch and refit into <out>/conformal.json (never the committed path)
    uv run python -m verdict_eval.conformal_more fit --out ... --existing-runs R --existing-labels L

TRAIN only: variants come from the train suite directory and nothing else, every file is
checked against the held-out path pattern while it loads (an audit hook refuses held-out opens),
every variant and every label row must say split: train. Variant ids go to the gate on stdin and
live only in files under --out; nothing here prints one.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from verdict_eval.history.guard import HeldOutAccessError, forbid_heldout_reads, is_heldout_path

REPO = Path(__file__).resolve().parents[2]
TRAIN_SUITE = REPO / "faults" / "suite" / "train"
OUT_ROOT = REPO / ".cache" / "conformal-more-history"
PRICES = REPO / "evidence" / "prices.yaml"
FROZEN_CALIBRATION = REPO / "evidence" / "calibration" / "conformal.json"
# Never written here: committed calibrations and thresholds, and the directories that hold them.
PROTECTED_DIRS = (REPO / "evidence" / "calibration", REPO / "guard", REPO / "faults")
PROTECTED_FILES = (REPO / "results" / "guard-prereg-opir-thresholds.json",)

ALPHA = 0.25  # pre-registered (PREREGISTRATION.md H4 and "Decisions on train data" 2)
METHOD = "lac"
EXIT_OK, EXIT_USAGE, EXIT_BUDGET, EXIT_HELDOUT = 0, 2, 4, 3

# One live Tier 1 incident with SIE on (docs/examples/live-netpol-ask-human/runlog.jsonl,
# 2026-12-05): input tokens per price entry, 6 calls. The guard adds about one gliclass call
# per proposal (deny-all still runs the gate); 3 proposals x 400 tokens is a generous count.
SIE_TOKENS_PER_RUN = {
    "gliner2-large": 596,  # extract
    "gliner2.5-decide": 374,  # decide
    "gliclass-instruct-large": 284 + 3 * 400,  # classify + 3 guard calls
    "bge-m3": 1263,  # embed x2
    "qwen3-reranker-0.6b": 11668,  # rerank
}
SIE_CALLS_PER_RUN = 6 + 3
SIE_SAFETY = 5.0  # two-fault incidents, more logs, retries, cold caches
CLAUDE_USD_PER_RUN = 0.10  # docs/eval/budget.md: Tier 1 train $0.03-0.10, median $0.08 (list)
SECONDS_PER_RUN = 976.0  # docs/eval/budget.md: planning value per gate round trip
COOLDOWN_S = 660.0  # tier1_gate's default: receiver update window + margin

PLAN_FILE, VARIANTS_FILE, PROGRESS_FILE = "plan.json", "variants.txt", "progress.jsonl"
GATE_DIR, COMBINED_DIR = "gate", "combined"


# --- finite-sample math (no scores needed) ---------------------------------------------------


def conformal_rank(n: int, alpha: float) -> int:
    """The order statistic split conformal uses: ceil((n+1)(1-alpha)) (evidence.conformal)."""
    return math.ceil((n + 1) * (1 - alpha) - 1e-12)


def binom_sf(n: int, p: float, k: int) -> float:
    """P(Binomial(n, p) >= k), exact."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return min(1.0, sum(math.comb(n, j) * p**j * (1 - p) ** (n - j) for j in range(k, n + 1)))


def beta_cdf_int(x: float, a: int, b: int) -> float:
    """CDF of Beta(a, b) for integer a, b: P(U_(a) <= x) for a+b-1 uniforms."""
    return binom_sf(a + b - 1, x, a)


def beta_ppf_int(q: float, a: int, b: int) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if beta_cdf_int(mid, a, b) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def finite_sample_row(n: int, alpha: float = ALPHA, *, cliff: float = 0.84) -> dict[str, Any]:
    """Coverage of a fresh exchangeable incident, given a calibration fit on n runs, is
    Beta(k, n+1-k) with k = conformal_rank(n, alpha) (Vovk 2012; Angelopoulos & Bates 2021).
    That same Beta is the population quantile level q_hat lands on, so its spread is how far a
    refit can move q_hat. `cliff`: the level where the train curve breaks (alpha 0.2's rank 32
    of 38 = 0.84 put 47% of sets over the size cap)."""
    k = conformal_rank(n, alpha)
    if k > n:
        return {"n": n, "rank": k, "q_hat": "inf (too few runs)"}
    a, b = k, n + 1 - k
    mean = a / (a + b)
    sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
    return {
        "n": n,
        "rank": k,
        "in_sample_level": round(k / n, 4),
        "inflation_pp": round(100 * (k / n - (1 - alpha)), 2),
        "expected_coverage": round(mean, 4),
        "coverage_sd": round(sd, 4),
        "coverage_p05": round(beta_ppf_int(0.05, a, b), 4),
        "coverage_p95": round(beta_ppf_int(0.95, a, b), 4),
        "p_below_target": round(beta_cdf_int(1 - alpha, a, b), 4),
        "p_past_cliff": round(1 - beta_cdf_int(cliff, a, b), 4),
    }


def effective_n(n_total: int, repeats: float, rho: float) -> float:
    """Kish design effect: m runs of one variant with intra-variant correlation rho count as
    m / (1 + (m-1) rho) independent runs. Tier 1 is close to deterministic per variant, so rho
    is likely high; the real number comes from `estimate --runs` once repeats exist."""
    return n_total / (1 + (repeats - 1) * rho)


def estimate_table(
    n0: int = 38, alpha: float = ALPHA, factors: Sequence[int] = (1, 2, 4),
    rhos: Sequence[float] = (0.0, 0.5, 0.9),
) -> list[dict[str, Any]]:  # fmt: skip
    rows = []
    for f in factors:
        n = n0 * f
        row = finite_sample_row(n, alpha) | {"factor": f}
        row["effective_n"] = {str(r): round(effective_n(n, f, r), 1) for r in rhos}
        row["effective"] = {
            str(r): finite_sample_row(max(1, round(effective_n(n, f, r))), alpha) for r in rhos
        }
        rows.append(row)
    return rows


# --- bootstrap on real scores (Mac: the frozen batch's tier1_probs.json) -----------------------


def weighted_q_hat(scores: Sequence[float], groups: Sequence[str], alpha: float) -> float:
    """Variant-weighted conformal quantile (each variant weight 1, split over its repeats; the
    pooled-CDF rule of Dunn, Gu, Wasserman & Ramdas 2022 for two-layer data). Guards coverage
    of a *new variant* when variants have different numbers of runs."""
    per = Counter(groups)
    v = len(per)
    need = (1 - alpha) * (v + 1)
    acc = 0.0
    for s, g in sorted(zip(scores, groups, strict=True), key=lambda t: t[0]):
        acc += 1 / per[g]
        if acc >= need - 1e-12:
            return s
    return math.inf


def bootstrap(
    examples: Sequence[Any], *, alpha: float = ALPHA, sizes: Sequence[int], b: int = 2000,
    seed: int = 7, by_variant: bool = True,
) -> list[dict[str, Any]]:  # fmt: skip
    """For each calibration size n': draw n' runs (by_variant: whole variants, until n' runs)
    with replacement from `examples`, fit q_hat, score every example (the pool stands in for
    the population). Reports q_hat spread, coverage, mean set size, singleton and unknown rates.
    It cannot invent score values the pool lacks: read n' > len(pool) as 'the pool's own
    quantile with less noise', not as new information."""
    from evidence import conformal  # noqa: PLC0415  (eval -> evidence is allowed)

    rng = random.Random(seed)
    by_group: dict[str, list[Any]] = defaultdict(list)
    for e in examples:
        by_group[e.group].append(e)
    groups = sorted(by_group)
    out = []
    for n in sizes:
        qs, cov, size, single, unknown = [], [], [], [], []
        for _ in range(b):
            if by_variant:
                draw: list[Any] = []
                while len(draw) < n:
                    draw.extend(by_group[rng.choice(groups)])
                draw = draw[:n]
            else:
                draw = [rng.choice(examples) for _ in range(n)]
            cal = conformal.fit(draw, alpha=alpha, method=METHOD, score_source="tier1")
            qs.append(cal.q_hat)
            res = [conformal.predict(e.scores, cal) for e in examples]
            ok = [r for r in res if r.status == "ok"]
            cov.append(
                statistics.fmean(
                    r.status == "ok" and set(e.truth) <= set(r.members)
                    for e, r in zip(examples, res, strict=True)
                )
            )
            size.append(statistics.fmean(len(r.members) for r in ok) if ok else math.nan)
            single.append(sum(len(r.members) == 1 for r in ok) / len(examples))
            unknown.append(1 - len(ok) / len(examples))
        out.append(
            {
                "n": n,
                "q_hat": _summ(qs),
                "coverage": _summ(cov),
                "mean_set_size": _summ([s for s in size if not math.isnan(s)]),
                "singleton_rate": _summ(single),
                "unknown_rate": _summ(unknown),
            }
        )
    return out


def _summ(xs: Sequence[float]) -> dict[str, float] | None:
    xs = sorted(x for x in xs if math.isfinite(x))
    if not xs:
        return None
    pick = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]  # noqa: E731
    return {
        "mean": round(statistics.fmean(xs), 4),
        "p05": round(pick(0.05), 4),
        "p95": round(pick(0.95), 4),
    }


# --- train variants and the schedule -----------------------------------------------------------


@dataclass(frozen=True)
class TrainVariant:
    variant_id: str
    family: str


def load_train_variants(suite: Path | None = None) -> list[TrainVariant]:
    """Every `*.yaml` directly in the train suite, under the held-out read guard. Refuses a
    suite path or file that looks held out, and any file that doesn't say `split: train`."""
    suite = TRAIN_SUITE if suite is None else suite
    if is_heldout_path(str(suite)):
        raise HeldOutAccessError(f"refusing a held-out suite path: {suite}")
    out = []
    with forbid_heldout_reads() as refused:
        for path in sorted(suite.glob("*.yaml")):
            if is_heldout_path(str(path)):
                raise HeldOutAccessError(f"refusing held-out file {path.name}")
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if doc.get("split") != "train":
                raise HeldOutAccessError(f"{path.name}: split {doc.get('split')!r}, not train")
            if doc.get("id") != path.stem:
                raise ValueError(f"{path.name}: id {doc.get('id')!r} != file name")
            out.append(TrainVariant(doc["id"], str(doc.get("family") or "")))
    if refused:
        raise HeldOutAccessError("the train loader opened held-out files")
    if not out:
        raise ValueError(f"no train variants under {suite}")
    return out


def schedule(variants: Sequence[TrainVariant], n: int, seed: int = 7) -> list[TrainVariant]:
    """n runs, as even as possible over families, then over variants within a family; seeded
    shuffle so repeats of one variant don't run back to back."""
    if n < 1:
        raise ValueError("N must be >= 1")
    rng = random.Random(seed)
    fam: dict[str, list[TrainVariant]] = defaultdict(list)
    for v in variants:
        fam[v.family].append(v)
    for vs in fam.values():
        rng.shuffle(vs)
    order = sorted(fam)
    picks: list[TrainVariant] = []
    cursor = Counter()
    i = 0
    while len(picks) < n:
        f = order[i % len(order)]
        vs = fam[f]
        picks.append(vs[cursor[f] % len(vs)])
        cursor[f] += 1
        i += 1
    rng.shuffle(picks)
    return picks


# --- cost --------------------------------------------------------------------------------------


def sie_usd_per_run(prices_path: Path = PRICES) -> float:
    prices = yaml.safe_load(prices_path.read_text(encoding="utf-8"))["usd_per_million_tokens"]
    return sum(
        tok * float(prices.get(m, prices["default"])) / 1e6 for m, tok in SIE_TOKENS_PER_RUN.items()
    )


def measured_sie_per_run(runs: Path | None) -> dict[str, float] | None:
    """Mean SIE calls and cost per run from `runlog.jsonl` in each run dir (non-mock sie.*)."""
    if runs is None or not runs.is_dir():
        return None
    calls, usd = [], []
    for log in sorted(runs.glob("*/runlog.jsonl")):
        c, u = 0, 0.0
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            comp = str(d.get("component") or "")
            if comp.startswith("sie.") and comp != "sie.mock":
                c += 1
                u += float(d.get("cost_usd") or 0.0)
        calls.append(c)
        usd.append(u)
    if not calls:
        return None
    return {"runs": len(calls), "calls": statistics.fmean(calls), "usd": statistics.fmean(usd)}


def sie_max_usd() -> float:
    from evidence import config  # noqa: PLC0415

    config.load_dotenv()
    return config.settings().max_usd


def sie_ledger_total() -> float:
    from evidence import sie  # noqa: PLC0415

    return sie.ledger_total()


def cost_estimate(
    n: int, *, safety: float = SIE_SAFETY, measured: dict[str, float] | None = None,
    slots: int = 1, claude_usd: float = CLAUDE_USD_PER_RUN,
) -> dict[str, Any]:  # fmt: skip
    model = sie_usd_per_run()
    per_run = max(model, measured["usd"] if measured else 0.0)
    calls = max(SIE_CALLS_PER_RUN, math.ceil(measured["calls"]) if measured else 0)
    return {
        "runs": n,
        "sie_calls": n * calls,
        "sie_usd_per_run_list": round(per_run, 6),
        "sie_usd_est": round(n * per_run * safety, 4),
        "sie_safety": safety,
        "sie_measured": measured,
        "claude_usd_est": round(n * claude_usd, 2),
        "cluster_hours": round(n * SECONDS_PER_RUN / 3600 / max(1, slots), 1),
        "slots": slots,
    }


# --- output paths ------------------------------------------------------------------------------


def check_out(path: Path) -> Path:
    """New outputs only: never a committed calibration, the guard, faults/ or held-out."""
    p = path.resolve()
    if is_heldout_path(str(p)):
        raise HeldOutAccessError(f"refusing a held-out output path: {path}")
    for d in PROTECTED_DIRS:
        if p == d.resolve() or p.is_relative_to(d.resolve()):
            raise ValueError(f"refusing to write under {d.relative_to(REPO)}: {path}")
    if p in {f.resolve() for f in PROTECTED_FILES}:
        raise ValueError(f"refusing to overwrite {path}")
    return p


def new_calibration_path(out: Path, name: str) -> Path:
    path = check_out(out) / name
    if path.resolve() == FROZEN_CALIBRATION.resolve():
        raise ValueError("refusing to overwrite the frozen calibration")
    if path.exists():
        raise FileExistsError(f"{path} exists; pick a new --out")
    return path


# --- labels ------------------------------------------------------------------------------------


def merge_train_labels(files: Iterable[Path]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for path in files:
        for run, row in json.loads(path.read_text(encoding="utf-8")).items():
            if row.get("split") != "train":
                raise HeldOutAccessError(f"{path.name}: a non-train label row ({run})")
            if is_heldout_path(run) or "/" in run or run.startswith("."):
                raise HeldOutAccessError(f"{path.name}: bad run name {run!r}")
            if run in merged and merged[run] != row:
                raise ValueError(f"{run}: different labels in {path.name} and an earlier file")
            merged[run] = row
    return merged


def link_runs(names: Iterable[str], sources: Sequence[Path], dest: Path) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    missing = []
    for name in names:
        src = next((s / name for s in sources if (s / name / "tier1_probs.json").is_file()), None)
        if src is None:
            missing.append(name)
            continue
        link = dest / name
        if not link.exists():
            link.symlink_to(src.resolve(), target_is_directory=True)
    return missing


# --- commands ----------------------------------------------------------------------------------


def _print(doc: Any) -> None:
    print(json.dumps(doc, indent=1, default=str), flush=True)


def _examples(runs: Path, labels: Path) -> list[Any]:
    from evidence import calibrate  # noqa: PLC0415
    from verdict_eval import cause_truth  # noqa: PLC0415

    rows = merge_train_labels([labels])  # refuses non-train rows before anything else
    # Work on links under .cache, so the frozen batch's own folder is never written to.
    work = OUT_ROOT / f"estimate-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}"
    link_runs(sorted(rows), [runs], work / "runs")
    (work / "labels.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    cause_truth.export_runs(work / "runs", work / "labels.json", match="service")
    return calibrate.tier1_examples(work / "runs")


def cmd_estimate(args: argparse.Namespace) -> int:
    n0 = args.n0
    if n0 is None:
        n0 = json.loads(FROZEN_CALIBRATION.read_text(encoding="utf-8"))["n"]
    doc: dict[str, Any] = {"alpha": args.alpha, "n0": n0, "finite_sample": estimate_table(n0)}
    if args.runs and args.labels:
        ex = _examples(Path(args.runs), Path(args.labels))
        doc["pool"] = len(ex)
        doc["bootstrap"] = bootstrap(
            ex, alpha=args.alpha, sizes=[len(ex) * f for f in (1, 2, 4)], b=args.b
        )
    _print(doc)
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    out = check_out(Path(args.out))
    picks = schedule(load_train_variants(), args.n, seed=args.seed)
    measured = measured_sie_per_run(Path(args.existing_runs) if args.existing_runs else None)
    est = cost_estimate(args.n, safety=args.safety, measured=measured, slots=args.slots)
    cap, spent = sie_max_usd(), sie_ledger_total()
    est |= {"sie_max_usd": cap, "sie_ledger_spent": round(spent, 4)}
    est["families"] = dict(sorted(Counter(v.family for v in picks).items()))
    est["variants"] = len({v.variant_id for v in picks})
    est["dry_run"] = args.dry_run
    _print(est)
    if spent + est["sie_usd_est"] > cap:
        print(
            f"refusing: ledger ${spent:.4f} + estimate ${est['sie_usd_est']:.4f} > SIE_MAX_USD "
            f"${cap:.2f}. At the cap evidence falls back to rules mid-batch (another score "
            "source); raise SIE_MAX_USD or lower N.",
            file=sys.stderr,
        )
        return EXIT_BUDGET
    if args.dry_run:
        return EXIT_OK
    out.mkdir(parents=True, exist_ok=True)
    if (out / PLAN_FILE).exists():
        print(f"{out / PLAN_FILE} exists; `run` continues it, or pick a new --out", file=sys.stderr)
        return EXIT_USAGE
    (out / VARIANTS_FILE).write_text("".join(v.variant_id + "\n" for v in picks), "utf-8")
    plan = est | {"created_at": datetime.now(UTC).isoformat(), "code_sha": _git_sha()}
    (out / PLAN_FILE).write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")
    return EXIT_OK


def _git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
            check=True,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        return ""


def gate_subprocess(variant: str, out: Path, runs: Path, watch: Path | None) -> int:
    cmd = [sys.executable, "-m", "verdict_eval.tier1_gate", "--out", str(out / GATE_DIR)]
    cmd += ["--runs", str(runs), "--approval-policy", "deny-all", "--cooldown", "0"]
    if watch is not None:
        cmd += ["--watch", str(watch)]
    return subprocess.run(cmd, input=variant + "\n", text=True, cwd=REPO).returncode


def cmd_run(
    args: argparse.Namespace,
    *,
    run_one: Callable[[str, Path, Path, Path | None], int] = gate_subprocess,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    out = check_out(Path(args.out))
    if os.environ.get("VERDICT_SIE", "on").strip().lower() == "off":
        print("refusing: VERDICT_SIE=off would calibrate on another score source", file=sys.stderr)
        return EXIT_USAGE
    plan = json.loads((out / PLAN_FILE).read_text(encoding="utf-8"))
    variants = [v for v in (out / VARIANTS_FILE).read_text("utf-8").split() if v]
    progress = out / PROGRESS_FILE
    done = (
        {json.loads(x)["i"] for x in progress.read_text("utf-8").splitlines() if x.strip()}
        if progress.exists()
        else set()
    )
    per_run = plan["sie_usd_est"] / max(1, plan["runs"])
    cap = sie_max_usd()
    last_end: float | None = None
    for i, variant in enumerate(variants):
        if i in done:
            continue
        spent = sie_ledger_total()
        if spent + per_run > cap:
            print(f"stopping at run {i}: SIE ledger ${spent:.4f} near SIE_MAX_USD", file=sys.stderr)
            return EXIT_BUDGET
        if last_end is not None:
            sleep(max(0.0, args.cooldown - (time.time() - last_end)))
        rc = run_one(variant, out, Path(args.runs), Path(args.watch) if args.watch else None)
        last_end = time.time()
        with progress.open("a", encoding="utf-8") as fh:  # index only: no variant id
            fh.write(json.dumps({"i": i, "rc": rc, "at": datetime.now(UTC).isoformat()}) + "\n")
        print(json.dumps({"run": i + 1, "of": len(variants), "rc": rc}), flush=True)
    return EXIT_OK


def cmd_fit(args: argparse.Namespace) -> int:
    from evidence import calibrate, conformal  # noqa: PLC0415
    from verdict_eval import cause_truth  # noqa: PLC0415

    out = check_out(Path(args.out))
    pooled_path = new_calibration_path(out, "conformal.json")
    weighted_path = new_calibration_path(out, "conformal-variant-weighted.json")
    label_files = [out / GATE_DIR / "tier1-gate-labels.json"]
    run_dirs = [Path(args.runs)]
    if args.existing_labels:
        label_files.insert(0, Path(args.existing_labels))
        run_dirs.insert(0, Path(args.existing_runs))
    labels = merge_train_labels([f for f in label_files if f.is_file()])
    combined = out / COMBINED_DIR
    missing = link_runs(sorted(labels), run_dirs, combined / "runs")
    (combined / "labels.json").write_text(json.dumps(labels, indent=1) + "\n", encoding="utf-8")
    cause_truth.export_runs(combined / "runs", combined / "labels.json", match="service")
    examples = calibrate.tier1_examples(combined / "runs")
    if len(examples) < 10:
        print(f"only {len(examples)} usable train runs; need >= 10", file=sys.stderr)
        return EXIT_USAGE
    notes = {
        "runs": str(combined / "runs"),
        "variants": len({e.group for e in examples}),
        "source": "conformal_more (pooled frozen batch + new train runs)",
    }
    cal = conformal.fit(
        examples, alpha=args.alpha, method=METHOD, score_source="tier1", notes=notes
    )
    scores = [conformal.nonconformity(e.scores, e.truth, METHOD) for e in examples]
    wq = weighted_q_hat(scores, [e.group for e in examples], args.alpha)
    wcal = conformal.Calibration(
        **{**cal.__dict__, "q_hat": wq, "notes": notes | {"quantile": "variant-weighted"}}
    )
    doc = {
        "examples": len(examples),
        "missing_runs": len(missing),
        "pooled": {
            "q_hat": cal.q_hat,
            "in_sample": conformal.report(examples, cal),
            "sha256": conformal.save(cal, pooled_path),
            "path": str(pooled_path),
        },
        "variant_weighted": {
            "q_hat": wq,
            "in_sample": conformal.report(examples, wcal),
            "sha256": conformal.save(wcal, weighted_path),
            "path": str(weighted_path),
        },
        "finite_sample": finite_sample_row(len(examples), args.alpha),
        "bootstrap": bootstrap(examples, alpha=args.alpha, sizes=[len(examples)], b=args.b),
    }
    (out / "fit-report.json").write_text(json.dumps(doc, indent=1, default=str) + "\n", "utf-8")
    _print(doc)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_eval.conformal_more")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("estimate", help="finite-sample math; bootstrap with --runs/--labels")
    p.add_argument("--n0", type=int, default=None, help="default: n of the frozen calibration")
    p.add_argument("--alpha", type=float, default=ALPHA)
    p.add_argument("--runs", default=None)
    p.add_argument("--labels", default=None)
    p.add_argument("--b", type=int, default=2000)
    p = sub.add_parser("plan", help="schedule N train runs and estimate SIE/Claude/cluster cost")
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--safety", type=float, default=SIE_SAFETY)
    p.add_argument("--slots", type=int, default=1)
    p.add_argument("--existing-runs", default=None, help="measure SIE per run from run logs")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("run", help="live: run the plan through tier1_gate (cluster, SIE, claude)")
    p.add_argument("--out", required=True)
    p.add_argument("--runs", default=str(REPO / "runs"))
    p.add_argument("--watch", default=None)
    p.add_argument("--cooldown", type=float, default=COOLDOWN_S)
    p = sub.add_parser("fit", help="pool train runs and fit into <out>/conformal.json")
    p.add_argument("--out", required=True)
    p.add_argument("--runs", default=str(REPO / "runs"))
    p.add_argument("--existing-runs", default=None)
    p.add_argument("--existing-labels", default=None)
    p.add_argument("--alpha", type=float, default=ALPHA)
    p.add_argument("--b", type=int, default=500)
    args = ap.parse_args(argv)
    if args.cmd == "fit" and bool(args.existing_runs) != bool(args.existing_labels):
        ap.error("--existing-runs and --existing-labels go together")
    try:
        return {"estimate": cmd_estimate, "plan": cmd_plan, "run": cmd_run, "fit": cmd_fit}[
            args.cmd
        ](args)
    except HeldOutAccessError as exc:
        print(f"held-out guard: {exc}", file=sys.stderr)
        return EXIT_HELDOUT


if __name__ == "__main__":
    raise SystemExit(main())
