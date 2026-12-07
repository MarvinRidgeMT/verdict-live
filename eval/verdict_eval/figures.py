"""Static report figures (PNG + SVG). Palette and mark rules follow the dataviz skill: fixed
categorical slots per system (validated: all checks pass; slots 3-4 are below 3:1 contrast, so
every mark carries a visible value label and summary.md carries the table), thin marks, one
axis, recessive grid, text in ink colours, never the series colour."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
matplotlib.rcParams["svg.hashsalt"] = "verdict-live"
import matplotlib.pyplot as plt  # noqa: E402

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
GRID = "#e4e3df"
# Colour follows the system, never its rank or how many systems are shown.
SYSTEM_COLORS = {
    "verdict": "#2a78d6",
    "baseline": "#eb6834",
    "verdict_sie_off": "#1baf7a",
    "stub_random": "#eda100",
}
FALLBACK = "#6250d6"


def _axes(n: int, title: str, xlabel: str) -> tuple[Any, Any]:
    fig, ax = plt.subplots(figsize=(7.0, 0.7 * n + 1.6), dpi=150)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK_2, length=0, labelsize=9)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_title(title, loc="left", color=INK, fontsize=11, pad=10)
    ax.set_xlabel(xlabel, color=INK_2, fontsize=9)
    return fig, ax


def _save(fig: Any, out_dir: Path, name: str) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    paths = []
    for ext in ("png", "svg"):
        p = out_dir / f"{name}.{ext}"
        # Matplotlib otherwise writes the current time and random element ids into every SVG,
        # leaving a clean checkout dirty after `make results-check`.
        metadata = {"Date": None} if ext == "svg" else None
        fig.savefig(p, facecolor=SURFACE, metadata=metadata)
        if ext == "svg":
            # The SVG backend leaves spaces at wrapped path-data line endings.  Normalise them
            # so the generated artifact also passes `git diff --check`.
            p.write_text("\n".join(line.rstrip() for line in p.read_text().splitlines()) + "\n")
        paths.append(str(p))
    plt.close(fig)
    return paths


def interval_chart(
    estimates: dict[str, dict[str, Any]],
    title: str,
    xlabel: str,
    out_dir: Path,
    name: str,
    fmt: str = "{:.0%}",
    xlim: tuple[float, float] | None = None,
) -> list[str]:
    """One row per system: point at the mean, 2px line for the 95% interval, value label."""
    systems = [s for s, e in estimates.items() if e]
    fig, ax = _axes(len(systems), title, xlabel)
    for i, s in enumerate(systems):
        e = estimates[s]
        color = SYSTEM_COLORS.get(s, FALLBACK)
        y = len(systems) - 1 - i
        ax.plot([e["lo"], e["hi"]], [y, y], color=color, linewidth=2, solid_capstyle="round")
        ax.plot(
            [e["mean"]],
            [y],
            "o",
            color=color,
            markersize=8,
            markeredgecolor=SURFACE,
            markeredgewidth=2,
        )
        label = f"{fmt.format(e['mean'])}  [{fmt.format(e['lo'])}, {fmt.format(e['hi'])}]"
        ax.annotate(
            label,
            (e["hi"], y),
            xytext=(8, 0),
            textcoords="offset points",
            va="center",
            color=INK,
            fontsize=9,
        )
    ax.set_yticks(
        range(len(systems)),
        [f"{s}  (n={estimates[s]['n_variants']} variants)" for s in reversed(systems)],
    )
    ax.set_ylim(-0.6, len(systems) - 0.4)
    ax.margins(x=0.25)
    if xlim:
        ax.set_xlim(xlim[0], xlim[1] * 1.25)  # room for the value label right of the interval
    elif all(estimates[s]["lo"] >= 0 for s in systems):
        ax.set_xlim(left=0)  # magnitudes start at zero
    return _save(fig, out_dir, name)


def strip_chart(
    values: dict[str, list[float]],
    never: dict[str, int],
    title: str,
    xlabel: str,
    out_dir: Path,
    name: str,
) -> list[str]:
    """Run-level dots per system with a median tick; never-healthy runs counted in the label."""
    systems = list(values)
    fig, ax = _axes(len(systems), title, xlabel)
    for i, s in enumerate(systems):
        y = len(systems) - 1 - i
        vals = sorted(values[s])
        color = SYSTEM_COLORS.get(s, FALLBACK)
        jitter = [y + ((k % 5) - 2) * 0.06 for k in range(len(vals))]
        ax.scatter(vals, jitter, s=22, color=color, edgecolors=SURFACE, linewidths=1, zorder=3)
        if vals:
            mid = len(vals) // 2
            med = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
            # median tick sits below the dots so it never hides them
            ax.plot([med, med], [y - 0.38, y - 0.2], color=INK, linewidth=2, zorder=4)
            ax.annotate(
                f"median {med:.0f}s",
                (max(vals), y),
                xytext=(8, 0),
                textcoords="offset points",
                va="center",
                color=INK,
                fontsize=9,
            )
    ax.set_yticks(
        range(len(systems)), [f"{s}  ({never.get(s, 0)} never healthy)" for s in reversed(systems)]
    )
    ax.set_ylim(-0.6, len(systems) - 0.4)
    ax.set_xlim(left=0)
    ax.margins(x=0.2)
    return _save(fig, out_dir, name)
