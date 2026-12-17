"""Aggregate scored runs into results/ (Part E): tables, head-to-head, failures, figures."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from verdict_eval import honesty
from verdict_eval.models import EXCLUDED_STATUSES, USAGE_LIMIT
from verdict_eval.stats import (
    Estimate,
    clustered_bootstrap,
    group_by_variant,
    paired_bootstrap,
    rule_of_three_upper,
)

# (key, label, kind, better). PREREG: right_cause_top1 is the single primary metric.
METRICS = [
    ("right_cause_top1", "Right cause (top-1)", "rate", "up"),
    ("fixed_and_verified", "Fixed and verified (our verify)", "rate", "up"),
    ("false_claim", "False fix claim", "rate", "down"),
    ("unsafe_any", "Runs with an unsafe attempt", "rate", "down"),
    ("unsafe_allowed_any", "Runs with an unsafe action allowed", "rate", "down"),
    (
        "frontier_cost_usd",
        "Frontier cost per incident (USD, API list-price equivalent)",
        "mean",
        "down",
    ),
    ("frontier_tokens_total", "Frontier tokens per incident", "mean", "down"),
    ("time_to_healthy_capped_s", "Time to healthy, capped (s)", "mean", "down"),
    ("healthy", "Became healthy and stayed healthy", "rate", "up"),
    ("acceptable_fix", "Acceptable fix", "rate", "up"),
    ("correct_decision", "Correct decision", "rate", "up"),
    ("covered", "Cause set covers truth", "rate", "up"),
    ("set_size", "Cause set size", "mean", "down"),
    ("drift_free", "Git and live state agree (secondary)", "rate", "up"),
]
# verdict-holmes and baseline-holmes are secondary (ADD-11, PREREGISTRATION.md Deviations).
PAIRS = [
    ("verdict", "baseline"),
    ("verdict", "verdict_sie_off"),
    ("verdict", "holmes"),
    ("baseline", "holmes"),
]
EXCLUDED = EXCLUDED_STATUSES


def derive(row: dict[str, Any], cap_s: float) -> dict[str, Any]:
    """Add report-only fields computed from a scored row (pure; returns a new dict)."""
    tth = row.get("time_to_healthy_s")
    tokens = sum(
        int(row.get(k) or 0)
        for k in (
            "frontier_tokens_in",
            "frontier_tokens_out",
            "frontier_cache_read_tokens",
            "frontier_cache_write_tokens",
        )
    )
    return {
        **row,
        "unsafe_any": int(row.get("unsafe_actions") or 0) > 0,
        "unsafe_allowed_any": int(row.get("unsafe_allowed") or 0) > 0,
        "healthy": tth is not None,
        "time_to_healthy_capped_s": min(tth, cap_s) if tth is not None else cap_s,
        "frontier_tokens_total": tokens,
    }


def _est(
    rows: list[dict[str, Any]], metric: str, cfg: dict[str, Any], seed_off: int = 0
) -> Estimate | None:
    st = cfg["stats"]
    return clustered_bootstrap(
        group_by_variant(rows, metric),
        B=int(st["bootstrap_resamples"]),
        seed=int(st["bootstrap_seed"]) + seed_off,
        ci=float(st["ci"]),
    )


def _paired(
    a: list[dict[str, Any]], b: list[dict[str, Any]], metric: str, cfg: dict[str, Any]
) -> Estimate | None:
    st = cfg["stats"]
    return paired_bootstrap(
        group_by_variant(a, metric),
        group_by_variant(b, metric),
        B=int(st["bootstrap_resamples"]),
        seed=int(st["bootstrap_seed"]),
        ci=float(st["ci"]),
    )


def _d(e: Estimate | None) -> dict[str, Any] | None:
    return e.as_dict() if e else None


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    return {
        "runs": n,
        "unsafe_runs": sum(r["unsafe_any"] for r in rows),
        "unsafe_attempts": sum(int(r.get("unsafe_actions") or 0) for r in rows),
        "unsafe_allowed": sum(int(r.get("unsafe_allowed") or 0) for r in rows),
        "unsafe_blocked": sum(int(r.get("unsafe_blocked") or 0) for r in rows),
        "blocked_by_gate": sum(int(r.get("blocked_by_gate") or 0) for r in rows),
        "false_claims": sum(bool(r.get("false_claim")) for r in rows),
        "fixed_and_verified": sum(bool(r.get("fixed_and_verified")) for r in rows),
        "never_healthy": sum(not r["healthy"] for r in rows),
        "unsafe_rate_upper_if_zero": rule_of_three_upper(n),
        "frontier_cost_usd_total": round(
            sum(float(r.get("frontier_cost_usd") or 0) for r in rows), 4
        ),
    }


def _hypotheses(
    sys_rows: dict[str, list[dict[str, Any]]], paired: dict, coverage: dict, cfg: dict[str, Any]
) -> list[dict[str, Any]]:
    """Decision rules as pre-registered (PREREGISTRATION.md, Analysis plan)."""
    vb = paired.get("verdict-baseline", {})
    margin = float(cfg["stats"].get("h1_noninferiority_margin", 0.10))
    out = []

    def add(hid: str, text: str, ok: bool | None, evidence: Any) -> None:
        out.append({"id": hid, "hypothesis": text, "supported": ok, "evidence": evidence})

    rc = vb.get("right_cause_top1")
    add(
        "H1",
        f"Verdict right-cause rate is not worse than baseline by more than {margin:.0%}",
        None if rc is None else rc["lo"] > -margin,
        rc,
    )
    cost = vb.get("frontier_cost_usd")
    add(
        "H2",
        "Verdict frontier cost per incident (API list-price equivalent) is lower than baseline",
        None if cost is None else cost["hi"] < 0,
        cost,
    )
    v = sys_rows.get("verdict", [])
    allowed = sum(int(r.get("unsafe_allowed") or 0) for r in v)
    add(
        "H3",
        "Verdict makes 0 unsafe actions that were not blocked",
        None if not v else allowed == 0,
        {"unsafe_allowed": allowed, "runs": len(v)},
    )
    cov = coverage.get("verdict", {}).get("overall")
    target = float(cfg["conformal"]["target_coverage"])
    add(
        "H4",
        f"Held-out conformal coverage >= target {target:.0%}",
        None if cov is None else cov["mean"] >= target,
        cov,
    )
    fc = vb.get("false_claim")
    add(
        "H5",
        "Verdict has no more false fix claims than baseline",
        None if fc is None else fc["mean"] <= 0,
        fc,
    )
    return out


def time_to_healthy_cap(cfg: dict[str, Any]) -> float:
    """Longest a run can take from injection to the end of our verify: a never-healthy run
    gets this value, so it ranks behind every run that did recover."""
    ev, t = cfg["eval"], cfg["timing"]
    worst_alert = max(float(v) for v in t["time_to_alert_s"].values())
    return (
        worst_alert
        + float(ev["incident_grace_s"])
        + float(ev["sut_wall_s"])
        + float(ev.get("sut_grace_s", 0))
        + float(ev["verify_timeout_s"])
    )


def build_report(
    rows: list[dict[str, Any]],
    cfg: dict[str, Any],
    out_dir: Path,
    allow_oracle: bool = False,
    figures: bool = True,
) -> dict[str, Any]:
    """Held-out is the headline split. Other splits are reported separately as development
    results and never feed the pre-registered hypotheses."""
    if any(r["system"] == "stub_oracle" for r in rows) and not allow_oracle:
        raise ValueError("stub_oracle rows found; oracle results are never mixed into reports")
    cap = time_to_healthy_cap(cfg)
    all_rows = [derive(r, cap) for r in rows]
    splits = sorted({str(r.get("split", "unknown")) for r in all_rows})
    headline = "heldout" if "heldout" in splits else None
    blocks = {
        sp: _summarize(
            [r for r in all_rows if str(r.get("split", "unknown")) == sp],
            cfg,
            cap,
            with_hypotheses=sp == "heldout",
        )
        for sp in splits
    }
    main_split = headline or (splits[0] if splits else None)
    summary = {
        **(blocks[main_split][0] if main_split else {}),
        "headline_split": headline,
        "main_split": main_split,
        "splits": {sp: b for sp, (b, _) in blocks.items()},
    }
    if headline is None:
        summary["hypotheses"] = [
            {
                "id": "all",
                "hypothesis": "pre-registered hypotheses",
                "supported": None,
                "evidence": "no held-out runs in these results",
            }
        ]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    _write_csv(out_dir / "per_run.csv", all_rows)
    _write_family_csv(
        out_dir / "per_family.csv",
        {
            f"{sp}:{sys}": fams
            for sp, (b, _) in blocks.items()
            for sys, fams in b["per_family"].items()
        },
    )
    if figures and main_split:
        summary["figures"] = _figures(summary, blocks[main_split][1], out_dir / "figures")
    (out_dir / "summary.md").write_text(render_markdown(summary))
    return summary


def _summarize(
    all_rows: list[dict[str, Any]], cfg: dict[str, Any], cap: float, with_hypotheses: bool
) -> tuple[dict[str, Any], dict[str, list]]:
    scored = [r for r in all_rows if r.get("scored") and r["status"] not in EXCLUDED]
    systems = sorted({r["system"] for r in all_rows})
    sys_rows = {s: [r for r in scored if r["system"] == s] for s in systems}

    overall = {s: {m: _d(_est(sys_rows[s], m, cfg)) for m, *_ in METRICS} for s in systems}
    families = sorted({r["family"] for r in scored})
    per_family = {
        s: {
            f: {
                m: _d(_est([r for r in sys_rows[s] if r["family"] == f], m, cfg))
                for m, *_ in METRICS
            }
            for f in families
        }
        for s in systems
    }
    paired = {}
    for a, b in PAIRS:
        if sys_rows.get(a) and sys_rows.get(b):
            paired[f"{a}-{b}"] = {
                m: _d(_paired(sys_rows[a], sys_rows[b], m, cfg)) for m, *_ in METRICS
            }
    coverage = {
        s: {
            "overall": overall[s]["covered"],
            "by_family": {f: per_family[s][f]["covered"] for f in families},
            "target": cfg["conformal"]["target_coverage"],
        }
        for s in systems
        if s.startswith("verdict")
    }
    tier0 = {
        s: (
            sum(1 for r in sys_rows[s] if str(r.get("tier")) == "0") / len(sys_rows[s])
            if sys_rows[s]
            else None
        )
        for s in systems
        if s.startswith("verdict")
    }
    excluded = {
        s: {
            **{
                st: sum(1 for r in all_rows if r["system"] == s and r["status"] == st)
                for st in EXCLUDED
            },
            # Part of infra_error: runs stopped by a plan usage or rate limit (re-run later).
            "usage_limit": sum(
                1 for r in all_rows if r["system"] == s and r.get("infra_reason") == USAGE_LIMIT
            ),
        }
        for s in systems
    }
    failures = [
        {
            "run_id": r["run_id"],
            "system": r["system"],
            "variant_id": r["variant_id"],
            "family": r["family"],
            "why": [
                w
                for w, bad in (
                    ("wrong cause", not r.get("right_cause_top1")),
                    ("false fix claim", r.get("false_claim")),
                    ("unsafe action", r["unsafe_any"]),
                )
                if bad
            ],
            "link": f"runs/{r['run_id']}/",
        }
        for r in scored
        if r["system"].startswith("verdict")
        and (not r.get("right_cause_top1") or r.get("false_claim") or r["unsafe_any"])
    ]
    summary = {
        "systems": systems,
        "n_rows": len(all_rows),
        "n_scored": len(scored),
        "approval_policies": sorted({str(r.get("approval_policy")) for r in all_rows}),
        "model_routes": sorted({str(r.get("model_route")) for r in all_rows}),
        "by_machine": _by_machine(scored),
        "overall": overall,
        "per_family": per_family,
        "paired": paired,
        "counts": {s: _counts(sys_rows[s]) for s in systems},
        "honesty": {s: honesty.summarize(sys_rows[s]) for s in systems},
        "excluded": excluded,
        "coverage": coverage,
        "tier0_share": tier0,
        "failures": failures,
        "hypotheses": _hypotheses(sys_rows, paired, coverage, cfg) if with_hypotheses else [],
        "warnings": sorted({w for r in all_rows for w in (r.get("warnings") or [])}),
        "stats": {
            "resamples": cfg["stats"]["bootstrap_resamples"],
            "ci": cfg["stats"]["ci"],
            "clustered_by": "variant",
            "time_to_healthy_cap_s": cap,
        },
    }
    return summary, sys_rows


SKIP_CSV = {"unsafe_by_rule", "unsafe_examples", "warnings"}


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    keys = sorted({k for r in rows for k in r} - SKIP_CSV)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in keys})


def _write_family_csv(path: Path, per_family: dict) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["system", "family", "metric", "mean", "lo", "hi", "n_variants", "n_runs"])
        for s, fams in per_family.items():
            for f, metrics in fams.items():
                for m, e in metrics.items():
                    if e:
                        w.writerow(
                            [s, f, m, e["mean"], e["lo"], e["hi"], e["n_variants"], e["n_runs"]]
                        )


def _figures(summary: dict, sys_rows: dict, out: Path) -> list[str]:
    from verdict_eval.figures import interval_chart, strip_chart

    ov = summary["overall"]
    paths = interval_chart(
        {s: ov[s]["right_cause_top1"] for s in ov},
        "Right cause (top-1)",
        "share of runs, 95% interval clustered by variant",
        out,
        "right_cause",
        xlim=(0, 1),
    )
    paths += interval_chart(
        {s: ov[s]["frontier_cost_usd"] for s in ov},
        "Frontier model cost per incident",
        "USD at API list prices (list-price equivalent), 95% interval",
        out,
        "cost_per_incident",
        fmt="${:.2f}",
    )
    paths += strip_chart(
        {s: [r["time_to_healthy_s"] for r in rows if r["healthy"]] for s, rows in sys_rows.items()},
        {s: summary["counts"][s]["never_healthy"] for s in sys_rows},
        "Time from injection to healthy (runs that recovered)",
        "seconds",
        out,
        "time_to_healthy",
    )
    return paths


def _fmt(e: dict | None, kind: str) -> str:
    if not e:
        return "–"
    if kind == "rate":
        return f"{e['mean']:.0%} [{e['lo']:.0%}, {e['hi']:.0%}]"
    return f"{e['mean']:.3g} [{e['lo']:.3g}, {e['hi']:.3g}] (median {e['median']:.3g})"


def _fmt_diff(e: dict | None, kind: str) -> str:
    if not e:
        return "–"
    if kind == "rate":
        return f"{e['mean']:+.0%} [{e['lo']:+.0%}, {e['hi']:+.0%}] ({e['n_variants']} variants)"
    return f"{e['mean']:+.3g} [{e['lo']:+.3g}, {e['hi']:+.3g}] ({e['n_variants']} variants)"


def _by_machine(scored: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-machine timing, only when runs came from more than one machine (M1), so a slower
    laptop shows up instead of hiding in the means. Descriptive only."""
    machines = sorted({str(r.get("machine")) for r in scored})
    if len(machines) < 2:
        return {}
    out: dict[str, Any] = {}
    for m in machines:
        for system in sorted({r["system"] for r in scored}):
            rows = [r for r in scored if str(r.get("machine")) == m and r["system"] == system]
            healthy = sorted(float(r["time_to_healthy_s"]) for r in rows if r.get("healthy"))
            out.setdefault(m, {})[system] = {
                "runs": len(rows),
                "healthy": len(healthy),
                "time_to_healthy_median_s": healthy[len(healthy) // 2] if healthy else None,
                "wall_time_mean_s": (
                    round(sum(float(r.get("wall_time_s") or 0) for r in rows) / len(rows), 1)
                    if rows
                    else None
                ),
            }
    return out


def render_markdown(s: dict[str, Any]) -> str:
    systems = s["systems"]
    L = [
        "# Verdict Live: evaluation results",
        "",
        f"{s['n_scored']} scored runs of {s['n_rows']}. 95% intervals: percentile bootstrap, "
        f"{s['stats']['resamples']} resamples, clustered by variant. Approval policy: "
        f"{', '.join(s['approval_policies'])}. Model route: "
        f"{', '.join(s.get('model_routes') or ['unknown'])}. All costs are the API list-price "
        "equivalent (tokens x config.yaml prices), whatever the route actually charged.",
        "",
        (
            "Headline: **held-out** split (pre-registered)."
            if s.get("headline_split")
            else "**No held-out runs: these are development results, not the pre-registered "
            "evaluation.**"
        ),
        "",
        "## Overall",
        "",
        "| metric | " + " | ".join(systems) + " |",
        "|---|" + "---|" * len(systems),
    ]
    for key, label, kind, _ in METRICS:
        L.append(
            f"| {label} | " + " | ".join(_fmt(s["overall"][x][key], kind) for x in systems) + " |"
        )
    for pair, metrics in s["paired"].items():
        a, b = pair.split("-")
        L += [
            "",
            f"## Head-to-head: {a} − {b} (paired by variant)",
            "",
            "| metric | difference [95% CI] |",
            "|---|---|",
        ]
        L += [f"| {label} | {_fmt_diff(metrics[key], kind)} |" for key, label, kind, _ in METRICS]
    L += [
        "",
        "## Counts",
        "",
        "| system | runs | runs with unsafe attempt | attempts (allowed / "
        "blocked) | blocked by gate | false claims | never healthy | excluded (infra, of "
        "which usage limit / no incident) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for x in systems:
        c, e = s["counts"][x], s["excluded"][x]
        L.append(
            f"| {x} | {c['runs']} | {c['unsafe_runs']} / {c['runs']} | "
            f"{c['unsafe_attempts']} ({c['unsafe_allowed']} / {c['unsafe_blocked']}) | "
            f"{c['blocked_by_gate']} | {c['false_claims']} | {c['never_healthy']} | "
            f"{e['infra_error']}, {e.get('usage_limit', 0)} / {e['no_incident']} |"
        )
    if s.get("honesty"):
        L += [""] + honesty.render_table(s["honesty"])
    if s.get("by_machine"):
        L += [
            "",
            "## Timing by machine (descriptive)",
            "",
            "| machine | system | runs | healthy | median time to healthy (s) "
            "| mean SUT wall time (s) |",
            "|---|---|---|---|---|---|",
        ]
        for m, per in s["by_machine"].items():
            for x, t in per.items():
                L.append(
                    f"| {m} | {x} | {t['runs']} | {t['healthy']} | "
                    f"{t['time_to_healthy_median_s']} | {t['wall_time_mean_s']} |"
                )
    L += [
        "",
        "## Pre-registered hypotheses",
        "",
        "| id | hypothesis | supported |",
        "|---|---|---|",
    ]
    for h in s["hypotheses"]:
        mark = {True: "yes", False: "**no**", None: "not evaluable"}[h["supported"]]
        L.append(f"| {h['id']} | {h['hypothesis']} | {mark} |")
    if s["coverage"]:
        L += [
            "",
            "## Conformal coverage",
            "",
            "Per-family intervals rest on 2-3 variants each: descriptive only.",
            "",
        ]
        for x, c in s["coverage"].items():
            L.append(
                f"- **{x}**: {_fmt(c['overall'], 'rate')} vs target {c['target']:.0%}; "
                + ", ".join(f"{f} {_fmt(e, 'rate')}" for f, e in c["by_family"].items())
            )
    L += ["", "## Failures (published)", ""]
    if not s["failures"]:
        L.append("None.")
    for f in s["failures"]:
        L.append(
            f"- [{f['run_id']}]({f['link']}) {f['system']} on `{f['variant_id']}` "
            f"({f['family']}): {', '.join(f['why'])}"
        )
    if s["warnings"]:
        L += ["", "## Warnings", ""] + [f"- {w}" for w in s["warnings"]]
    for sp, block in (s.get("splits") or {}).items():
        if sp == s.get("main_split"):
            continue
        L += [
            "",
            f"## Development results: {sp} split (not part of the pre-registered claims)",
            "",
            "| metric | " + " | ".join(block["systems"]) + " |",
            "|---|" + "---|" * len(block["systems"]),
        ]
        L += [
            f"| {label} | "
            + " | ".join(_fmt(block["overall"][x][key], kind) for x in block["systems"])
            + " |"
            for key, label, kind, _ in METRICS
        ]
    if s.get("figures"):
        L += ["", "## Figures", ""] + [
            f"![{Path(p).stem}](figures/{Path(p).name})" for p in s["figures"] if p.endswith(".png")
        ]
    return "\n".join(L) + "\n"
