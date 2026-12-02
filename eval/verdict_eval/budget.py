"""Time and cost estimate for an eval plan (Part F). One cluster runs one incident at a time.

Cost is the API list-price equivalent (tokens x config prices) on either model route. On the
claude_code route, `plan_fit` also checks the plan against the Max plan's usage limits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from verdict_eval.config import ConfigError, TokenUsage, cost_usd, tier1_settings, with_overrides

FRONTIER_SYSTEMS = ("verdict", "verdict_sie_off", "baseline", "holmes")
# Systems that always call the model through an API key, whatever model_route says: HolmesGPT
# calls Anthropic through LiteLLM and can't use the Max plan. Their spend is reported in the
# list-price equivalent but is not plan demand.
API_ONLY_SYSTEMS = ("holmes",)


@dataclass(frozen=True)
class Budget:
    runs: int
    hours: float
    worst_case_hours: float
    usd: float | None
    per_system_hours: dict[str, float]
    warnings: tuple[str, ...] = ()
    plan_usd: float | None = None  # usd without API_ONLY_SYSTEMS: what the Max plan must carry


@dataclass(frozen=True)
class Option:
    name: str
    description: str
    headline: Budget
    ablation: Budget | None
    overrides: dict[str, Any] = field(default_factory=dict)


def _tta(cfg: dict[str, Any], family: str) -> float:
    t = cfg["timing"]["time_to_alert_s"]
    return float(t.get(family, t["default"]))


def per_run_seconds(cfg: dict[str, Any], system: str, family: str, worst: bool = False) -> float:
    t, ev = cfg["timing"], cfg["eval"]
    sut = float(ev["sut_wall_s"]) if worst else float(t["sut_expected_s"][system])
    alert = _tta(cfg, family) + (float(ev["incident_grace_s"]) if worst else 0.0)
    verify = float(ev["verify_timeout_s"]) if worst else float(ev["verify_window_s"])
    return (
        float(t["reset_s"])
        + float(t["snapshot_s"])
        + float(t["inject_s"])
        + float(t["onset_delay_mean_s"])
        + alert
        + float(t["settle_s"])
        + sut
        + verify
        + float(t["verify_overhead_s"])
        + float(t["clear_s"])
    )


def run_cost_usd(cfg: dict[str, Any], system: str) -> float:
    tok = cfg["expected_tokens"].get(system)
    if not tok:
        return 0.0
    usage = TokenUsage(
        int(tok["input"]), int(tok["output"]), int(tok["cache_read"]), int(tok["cache_write"])
    )
    if usage.total == 0:
        return 0.0
    return cost_usd(cfg, tier1_settings(cfg)["model"], usage)


def estimate(
    cfg: dict[str, Any], variants_per_family: dict[str, int], systems: list[str], n: int
) -> Budget:
    secs = {s: 0.0 for s in systems}
    worst = 0.0
    runs = 0
    for fam, count in variants_per_family.items():
        for s in systems:
            secs[s] += count * n * per_run_seconds(cfg, s, fam)
            worst += count * n * per_run_seconds(cfg, s, fam, worst=True)
            runs += count * n
    warnings: list[str] = []
    usd: float | None = 0.0
    plan_usd: float | None = 0.0
    try:
        for s in systems:
            cost = sum(variants_per_family.values()) * n * run_cost_usd(cfg, s)
            usd += cost  # type: ignore[operator]
            if s not in API_ONLY_SYSTEMS:
                plan_usd += cost  # type: ignore[operator]
    except ConfigError as exc:
        usd = plan_usd = None
        warnings.append(str(exc))
    return Budget(
        runs=runs,
        hours=sum(secs.values()) / 3600,
        worst_case_hours=worst / 3600,
        usd=usd,
        per_system_hours={s: v / 3600 for s, v in secs.items()},
        warnings=tuple(warnings),
        plan_usd=plan_usd,
    )


def _option(
    cfg: dict[str, Any],
    name: str,
    desc: str,
    vpf: dict[str, int],
    systems: list[str],
    n: int,
    n_abl: int | None,
    overrides: dict[str, Any],
) -> Option:
    c = with_overrides(cfg, overrides)
    head = estimate(c, vpf, systems, n)
    abl = estimate(c, vpf, ["verdict_sie_off"], n_abl) if n_abl else None
    return Option(name, desc, head, abl, overrides)


def reduction_options(
    cfg: dict[str, Any], heldout_per_family: dict[str, int], systems: list[str], n: int
) -> list[Option]:
    """The spec's reductions, applied cumulatively in its order (A = as configured)."""
    n_abl_full = n
    n_abl = int(cfg["eval"]["n_repeats_ablation"])
    demo = set(cfg.get("demo_families", []))
    t = cfg["timing"]
    short_verify = {"eval.verify_window_s": 60, "eval.verify_timeout_s": 300}
    short_settle = {
        **short_verify,
        "timing.settle_s": 15,
        "eval.incident_grace_s": 60,
        "timing.reset_s": max(30, t["reset_s"] - 30),
        "eval.reset_window_s": 20,
        "timing.clear_s": max(45, t["clear_s"] - 30),
    }
    fewer = {f: (c if f in demo else max(1, c - 1)) for f, c in heldout_per_family.items()}
    return [
        _option(
            cfg,
            "A as configured",
            f"N={n} headline + N={n} ablation",
            heldout_per_family,
            systems,
            n,
            n_abl_full,
            {},
        ),
        _option(
            cfg,
            "B verify window 60s",
            "final verify window 120s -> 60s",
            heldout_per_family,
            systems,
            n,
            n_abl_full,
            short_verify,
        ),
        _option(
            cfg,
            "C shorter settle/timeouts",
            "B + settle 15s, grace 60s, faster reset/clear",
            heldout_per_family,
            systems,
            n,
            n_abl_full,
            short_settle,
        ),
        _option(
            cfg,
            "D fewer non-demo variants",
            "C + one fewer held-out variant for non-demo families",
            fewer,
            systems,
            n,
            n_abl_full,
            short_settle,
        ),
        _option(
            cfg,
            "E ablation N=3",
            f"D + ablation at N={n_abl}, headline stays N={n}",
            fewer,
            systems,
            n,
            n_abl,
            short_settle,
        ),
    ]


@dataclass(frozen=True)
class PlanFit:
    """Does a plan fit the subscription's usage limits? All money is API list-price equivalent.

    status: "fits", "tight" (over 80% of a usable limit), "throttled" (a 5-hour window fills
    up: the runner waits for resets, so the eval takes longer), "exceeds_weekly" (more than a
    week's usable limit), "unknown" (capacity not calibrated or prices null), "n/a" (api)."""

    status: str
    usd: float | None
    hours: float
    usd_per_window: float | None = None
    usd_per_week: float | None = None
    window_capacity: float | None = None
    weekly_capacity: float | None = None
    extra_hours: float = 0.0
    notes: tuple[str, ...] = ()


TIGHT = 0.8
WEEK_H = 168.0


def plan_fit(cfg: dict[str, Any], usd: float | None, hours: float) -> PlanFit:
    """Average demand per rolling window and per week against the calibrated capacity, with a
    share held back for the team's other Claude use. Runs are spread evenly over `hours` (one
    cluster, back to back), which is how the runner spends them."""
    route = dict(cfg.get("model_route") or {})
    name = {"claude_code": "plan"}.get(route.get("route"), route.get("route"))
    if usd is None:
        return PlanFit("unknown", None, hours, notes=("prices are null in config.yaml",))
    if name != "plan":
        return _credit_fit(route, usd, hours)
    plan = route.get("plan") or {}
    window_h = float(plan.get("window_h") or 5)
    usable = 1.0 - float(plan.get("reserve_share") or 0.0)
    per_window = usd if hours <= window_h else usd / hours * window_h
    per_week = usd if hours <= WEEK_H else usd / hours * WEEK_H
    cap_w = plan.get("window_capacity_usd")
    cap_wk = plan.get("weekly_capacity_usd")
    cap_w = None if cap_w is None else float(cap_w) * usable
    cap_wk = None if cap_wk is None else float(cap_wk) * usable
    base = dict(
        usd=usd,
        hours=hours,
        usd_per_window=per_window,
        usd_per_week=per_week,
        window_capacity=cap_w,
        weekly_capacity=cap_wk,
    )
    if cap_w is None and cap_wk is None:
        return PlanFit(
            "unknown",
            **base,
            notes=(
                "plan capacity not calibrated (model_route.plan in config.yaml); "
                "see docs/eval/budget.md, Calibrating",
            ),
        )
    notes: list[str] = []
    status, extra = "fits", 0.0
    if cap_wk is not None and per_week > cap_wk:
        status = "exceeds_weekly"
        extra = max(extra, usd / cap_wk * WEEK_H - hours)
        notes.append(f"needs ~{usd / cap_wk:.1f} weeks of usable weekly limit")
    if cap_w is not None and per_window > cap_w:
        status = status if status != "fits" else "throttled"
        extra = max(extra, usd / (cap_w / window_h) - hours)
        notes.append(f"each {window_h:g} h window needs ${per_window:,.0f} of ${cap_w:,.0f} usable")
    if status == "fits":
        ratios = [d / c for d, c in ((per_window, cap_w), (per_week, cap_wk)) if c]
        if ratios and max(ratios) > TIGHT:
            status = "tight"
            notes.append(f"uses {max(ratios):.0%} of a usable limit; other Claude use may tip it")
    return PlanFit(status, **base, extra_hours=extra, notes=tuple(notes))


def _credit_fit(route: dict[str, Any], usd: float, hours: float) -> PlanFit:
    """API-key routes: the eval is paid from prepaid credits (`model_route.api_credit_usd`,
    shared by every machine's key in the same Console org), less the reserve."""
    credit = route.get("api_credit_usd")
    if credit is None:
        return PlanFit("unknown", usd, hours, notes=("model_route.api_credit_usd not set",))
    usable = float(credit) * (1.0 - float((route.get("plan") or {}).get("reserve_share") or 0))
    share = usd / usable if usable else float("inf")
    status = "exceeds" if share > 1 else ("tight" if share > TIGHT else "fits")
    note = f"API credits: ${usd:,.0f} of ${usable:,.0f} usable (${float(credit):,.0f} total)"
    return PlanFit(status, usd, hours, usd_per_week=usd, weekly_capacity=usable, notes=(note,))


def format_plan_fit(fit: PlanFit) -> str:
    def usd(x: float | None) -> str:
        return "unknown" if x is None else f"${x:,.0f}"

    lines = [f"plan limits pre-flight: {fit.status.upper()}"]
    if fit.status != "n/a":
        lines.append(
            f"  demand (API list-price equivalent): {usd(fit.usd)} over {fit.hours:.1f} h = "
            f"{usd(fit.usd_per_window)} per window, {usd(fit.usd_per_week)} per week"
        )
        lines.append(
            f"  usable capacity: {usd(fit.window_capacity)} per window, "
            f"{usd(fit.weekly_capacity)} per week"
        )
    if fit.extra_hours > 0:
        lines.append(f"  expect ~{fit.extra_hours:.1f} h extra waiting for limits to reset")
    lines += [f"  - {n}" for n in fit.notes]
    return "\n".join(lines)


def on_plan_route(cfg: dict[str, Any]) -> bool:
    route = (cfg.get("model_route") or {}).get("route")
    return {"claude_code": "plan"}.get(route, route) == "plan"


def plan_totals(cfg: dict[str, Any], runs: list[tuple[str, str]]) -> tuple[float | None, float]:
    """(API list-price-equivalent USD the route's limit must carry, or None if unpriced;
    expected hours) for (system, family) runs. On the plan route, API-only systems (Holmes)
    take time but not plan usage; on an API route everything draws on the same credits."""
    hours = sum(per_run_seconds(cfg, s, f) for s, f in runs) / 3600
    skip = API_ONLY_SYSTEMS if on_plan_route(cfg) else ()
    try:
        usd = sum(run_cost_usd(cfg, s) for s, _ in runs if s not in skip)
    except ConfigError:
        return None, hours
    return usd, hours


def format_options(options: list[Option]) -> str:
    def usd(b: Budget | None) -> str:
        if b is None:
            return "-"
        return "unknown (prices null)" if b.usd is None else f"${b.usd:,.0f}"

    lines = [
        "| option | runs | headline h (worst) | ablation h | total h | list-price equiv. $ |",
        "|---|---|---|---|---|---|",
    ]
    for o in options:
        abl_h = o.ablation.hours if o.ablation else 0.0
        total_usd = (
            None
            if o.headline.usd is None or (o.ablation and o.ablation.usd is None)
            else o.headline.usd + (o.ablation.usd if o.ablation else 0.0)
        )
        runs = o.headline.runs + (o.ablation.runs if o.ablation else 0)
        lines.append(
            f"| {o.name} | {runs} | {o.headline.hours:.1f} ({o.headline.worst_case_hours:.1f}) | "
            f"{abl_h:.1f} | {o.headline.hours + abl_h:.1f} | "
            f"{'unknown (prices null)' if total_usd is None else f'${total_usd:,.0f}'} |"
        )
    return "\n".join(lines)
