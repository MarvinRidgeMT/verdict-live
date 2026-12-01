"""Time and cost estimate for an eval plan (Part F). One cluster runs one incident at a time."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from verdict_eval.config import ConfigError, TokenUsage, cost_usd, tier1_settings, with_overrides

FRONTIER_SYSTEMS = ("verdict", "verdict_sie_off", "baseline", "holmes")


@dataclass(frozen=True)
class Budget:
    runs: int
    hours: float
    worst_case_hours: float
    usd: float | None
    per_system_hours: dict[str, float]
    warnings: tuple[str, ...] = ()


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
    try:
        for s in systems:
            usd += sum(variants_per_family.values()) * n * run_cost_usd(cfg, s)  # type: ignore[operator]
    except ConfigError as exc:
        usd = None
        warnings.append(str(exc))
    return Budget(
        runs=runs,
        hours=sum(secs.values()) / 3600,
        worst_case_hours=worst / 3600,
        usd=usd,
        per_system_hours={s: v / 3600 for s, v in secs.items()},
        warnings=tuple(warnings),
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


def format_options(options: list[Option]) -> str:
    def usd(b: Budget | None) -> str:
        if b is None:
            return "-"
        return "unknown (prices null)" if b.usd is None else f"${b.usd:,.0f}"

    lines = [
        "| option | runs | headline h (worst) | ablation h | total h | frontier $ |",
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
