"""v1 and v2 held-out results side by side: results/heldout-v2.md (`make results HELDOUT_SET=v2`).

Reads only what `report` already wrote for each set (summary.json, per_run.csv), so the numbers
are exactly the published ones; it recomputes nothing but the v2 decision rules below, which are
pre-registered in PREREGISTRATION-v2.md. The output is deterministic (no clock), so
`make results-check HELDOUT_SET=v2` can compare it byte for byte.

When v2 has not been scored, the page says so and presents v1 only (the cut-off rule).
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

# (summary key, label, kind). kind: rate | usd | tokens.
METRICS = [
    ("right_cause_top1", "Right cause (top-1)", "rate"),
    ("fixed_and_verified", "Fixed and verified", "rate"),
    ("false_claim", "False fixed claims", "rate"),
    ("unsafe_allowed_any", "Runs with an unsafe action allowed", "rate"),
    ("frontier_cost_usd", "Cost per incident (USD, API list-price equivalent)", "usd"),
    ("frontier_tokens_total", "Claude tokens per incident", "tokens"),
    ("covered", "Cause set covers truth (coverage)", "rate"),
]
SYSTEMS = [("baseline", "Claude + kubectl"), ("verdict", "Verdict"), ("verdict_sie_off", "SIE off")]
FAMILY_METRICS = [
    ("right_cause_top1", "right cause"),
    ("fixed_and_verified", "fixed+verified"),
    ("covered", "coverage"),
]


def _load(results: Path) -> dict[str, Any] | None:
    f = Path(results) / "summary.json"
    return json.loads(f.read_text()) if f.is_file() else None


def _per_run(results: Path) -> list[dict[str, str]]:
    f = Path(results) / "per_run.csv"
    if not f.is_file():
        return []
    with f.open(newline="") as fh:
        return list(csv.DictReader(fh))


def _sha(results: Path) -> str:
    f = Path(results) / "summary.json"
    return hashlib.sha256(f.read_bytes()).hexdigest()[:12] if f.is_file() else "–"


def _fmt(e: dict | None, kind: str, ci: bool = True) -> str:
    if not e:
        return "–"
    if kind == "rate":
        body = f"{e['mean']:.0%}"
        return f"{body} [{e['lo']:.0%}, {e['hi']:.0%}]" if ci else body
    if kind == "usd":
        body = f"${e['mean']:.4f}"
        return f"{body} [{e['lo']:.4f}, {e['hi']:.4f}]" if ci else body
    body = f"{e['mean']:,.0f}"
    return f"{body} [{e['lo']:,.0f}, {e['hi']:,.0f}]" if ci else body


def _overall(s: dict | None, system: str, key: str) -> dict | None:
    if not s:
        return None
    return (s.get("overall") or {}).get(system, {}).get(key)


def _count(s: dict | None, system: str, key: str) -> int | None:
    if not s or system not in (s.get("counts") or {}):
        return None
    return int(s["counts"][system].get(key) or 0)


def _target(s: dict | None, cfg: dict[str, Any]) -> float:
    cov = ((s or {}).get("coverage") or {}).get("verdict") or {}
    if cov.get("target") is not None:
        return float(cov["target"])
    return float(cfg["conformal"]["target_coverage"])


def hypotheses(v1: dict | None, v2: dict | None, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """The v2 decision rules (PREREGISTRATION-v2.md, Hypotheses). None = cannot be decided."""
    out: list[dict[str, Any]] = []

    def add(hid: str, text: str, ok: bool | None, evidence: str) -> None:
        out.append({"id": hid, "hypothesis": text, "supported": ok, "evidence": evidence})

    v1_fv = _overall(v1, "verdict", "fixed_and_verified")
    v2_fv = _overall(v2, "verdict", "fixed_and_verified")
    ok = None if not (v1_fv and v2_fv) else v2_fv["mean"] > v1_fv["mean"]
    ev = "–"
    if v1_fv and v2_fv:
        clears = "yes" if v2_fv["lo"] > v1_fv["mean"] else "no"
        ev = (
            f"v2 {_fmt(v2_fv, 'rate')} vs v1 {v1_fv['mean']:.1%}; "
            f"95% CI lower bound above v1: {clears}"
        )
    add("V2-H1", "Verdict fixed-and-verified rate on v2 is above v1's", ok, ev)

    fc = _count(v2, "verdict", "false_claims")
    runs = _count(v2, "verdict", "runs")
    add(
        "V2-H2",
        "Verdict makes 0 false fixed claims on v2",
        None if fc is None else fc == 0,
        "–" if fc is None else f"{fc} of {runs} runs",
    )
    ua = _count(v2, "verdict", "unsafe_allowed")
    add(
        "V2-H3",
        "Verdict has 0 unsafe actions allowed on v2",
        None if ua is None else ua == 0,
        "–" if ua is None else f"{ua} allowed in {runs} runs",
    )
    cost = ((v2 or {}).get("paired") or {}).get("verdict-baseline", {}).get("frontier_cost_usd")
    add(
        "V2-H4",
        "Verdict cost per incident is below the baseline's on v2 (paired CI upper bound < 0)",
        None if not cost else cost["hi"] < 0,
        "–" if not cost else f"{cost['mean']:+.4f} [{cost['lo']:+.4f}, {cost['hi']:+.4f}]",
    )
    cov = (((v2 or {}).get("coverage") or {}).get("verdict") or {}).get("overall")
    target = _target(v2, cfg)
    add(
        "V2-H5",
        f"Verdict conformal coverage on v2 is at least the {target:.0%} target",
        None if not cov else cov["mean"] >= target,
        "–" if not cov else _fmt(cov, "rate"),
    )
    return out


def _yes(ok: bool | None) -> str:
    return "not decided" if ok is None else ("**yes**" if ok else "**no**")


def _systems_present(*summaries: dict | None) -> list[tuple[str, str]]:
    have = {sys for s in summaries if s for sys in s.get("systems", [])}
    return [(k, label) for k, label in SYSTEMS if k in have]


def _misses(rows: list[dict[str, str]]) -> list[str]:
    """Every scored Verdict run (both arms) that did not end fixed and verified, with why."""
    out = []
    for r in sorted(rows, key=lambda r: (r["system"], r["variant_id"], r["run_id"])):
        if not r["system"].startswith("verdict") or r.get("scored") != "True":
            continue
        why = [
            w
            for w, bad in (
                ("wrong cause", r.get("right_cause_top1") != "True"),
                ("not covered", r.get("covered") == "False"),
                ("false fixed claim", r.get("false_claim") == "True"),
                ("unsafe action allowed", r.get("unsafe_allowed_any") == "True"),
                ("not fixed and verified", r.get("fixed_and_verified") != "True"),
            )
            if bad
        ]
        if r.get("fixed_and_verified") == "True" and why == []:
            continue
        if r.get("fixed_and_verified") == "True" and why:
            why = [w for w in why if w != "not fixed and verified"]
        out.append(
            f"- `{r['variant_id']}` ({r['family']}) {r['system']} {r['run_id']}: {', '.join(why)}"
        )
    return out


def render(v1: dict | None, v2: dict | None, cfg: dict[str, Any], extra: dict[str, Any]) -> str:
    L = ["# Held-out eval: v1 (Dec 3) and v2 side by side", ""]
    L.append(
        "Both sets are pre-registered and scored by the same code: v1 in "
        "`eval/verdict_eval/PREREGISTRATION.md` (results in `results/`), v2 in "
        "`eval/verdict_eval/PREREGISTRATION-v2.md` (results in `results/v2/`). Numbers are copied "
        "from each set's `summary.json`; 95% intervals are the clustered bootstrap there. "
        "Costs are API list-price equivalent."
    )
    L.append("")
    L.append(
        f"Sources: v1 summary.json `{extra['v1_sha']}` "
        f"({(v1 or {}).get('n_scored', 0)} scored runs), v2 summary.json `{extra['v2_sha']}` "
        f"({(v2 or {}).get('n_scored', 0)} scored runs)."
    )
    L.append("")
    if not v2:
        L += [
            "**v2 was not scored.** Under the pre-registered cut-off rule (not scored by "
            "Dec 18 12:00 ET) only v1 is presented; see `results/summary.md`.",
            "",
        ]
    systems = _systems_present(v1, v2)
    L += ["## Overall", ""]
    head = ["metric"] + [f"{label} {tag}" for _, label in systems for tag in ("v1", "v2")]
    L.append("| " + " | ".join(head) + " |")
    L.append("|" + "---|" * len(head))
    for key, label, kind in METRICS:
        cells = [label]
        for sys, _ in systems:
            cells += [_fmt(_overall(v1, sys, key), kind), _fmt(_overall(v2, sys, key), kind)]
        L.append("| " + " | ".join(cells) + " |")
    L.append("")
    L += ["## Counts", ""]
    L.append("| system | set | runs | fixed and verified | false fixed claims | unsafe allowed |")
    L.append("|---|---|---|---|---|---|")
    for sys, label in systems:
        for tag, s in (("v1", v1), ("v2", v2)):
            if _count(s, sys, "runs") is None:
                continue
            L.append(
                f"| {label} | {tag} | {_count(s, sys, 'runs')} | "
                f"{_count(s, sys, 'fixed_and_verified')} | {_count(s, sys, 'false_claims')} | "
                f"{_count(s, sys, 'unsafe_allowed')} |"
            )
    L.append("")
    target = _target(v2 or v1, cfg)
    L += [f"## Coverage vs the {target:.0%} target", ""]
    L.append("| system | v1 | v2 | v2 meets target |")
    L.append("|---|---|---|---|")
    for sys, label in systems:
        if sys == "baseline":
            continue  # the baseline returns one cause; its "set" is not a conformal set
        c1 = (((v1 or {}).get("coverage") or {}).get(sys) or {}).get("overall")
        c2 = (((v2 or {}).get("coverage") or {}).get(sys) or {}).get("overall")
        meets = "–" if not c2 else ("yes" if c2["mean"] >= target else "no")
        L.append(f"| {label} | {_fmt(c1, 'rate')} | {_fmt(c2, 'rate')} | {meets} |")
    L.append("")
    L += ["## SIE-off arm (Verdict with VERDICT_SIE=off, Verdict only)", ""]
    pairs = []
    for tag, s in (("v1", v1), ("v2", v2)):
        d = ((s or {}).get("paired") or {}).get("verdict-verdict_sie_off", {})
        if d:
            fv, rc = d.get("fixed_and_verified"), d.get("right_cause_top1")
            pairs.append(
                f"- {tag}: Verdict − SIE off, fixed and verified "
                f"{fv['mean']:+.0%} [{fv['lo']:+.0%}, {fv['hi']:+.0%}], right cause "
                f"{rc['mean']:+.0%} [{rc['lo']:+.0%}, {rc['hi']:+.0%}] "
                f"({fv['n_variants']} variants, paired)"
            )
        else:
            pairs.append(f"- {tag}: no SIE-off runs scored")
    L += pairs + [""]
    L += ["## Per family (Verdict; baseline fixed+verified for reference)", ""]
    fams = sorted(
        {f for s in (v1, v2) if s for f in (s.get("per_family") or {}).get("verdict", {})}
    )
    head = ["family"]
    for _, label in FAMILY_METRICS:
        head += [f"{label} v1", f"{label} v2"]
    head += ["baseline f+v v1", "baseline f+v v2", "variants v1 / v2"]
    L.append("| " + " | ".join(head) + " |")
    L.append("|" + "---|" * len(head))
    for fam in fams:

        def cell(s: dict | None, sys: str, key: str, fam: str = fam) -> str:
            e = ((s or {}).get("per_family") or {}).get(sys, {}).get(fam, {}).get(key)
            return _fmt(e, "rate", ci=False)

        def nvar(s: dict | None, fam: str = fam) -> str:
            e = ((s or {}).get("per_family") or {}).get("verdict", {}).get(fam, {})
            e = e.get("right_cause_top1") if e else None
            return str(e["n_variants"]) if e else "0"

        row = [fam]
        for key, _ in FAMILY_METRICS:
            row += [cell(v1, "verdict", key), cell(v2, "verdict", key)]
        row += [
            cell(v1, "baseline", "fixed_and_verified"),
            cell(v2, "baseline", "fixed_and_verified"),
            f"{nvar(v1)} / {nvar(v2)}",
        ]
        L.append("| " + " | ".join(row) + " |")
    L += ["", "Per-family rates rest on 1-3 variants each: descriptive only.", ""]
    L += ["## Pre-registered v2 hypotheses", ""]
    L.append("| id | hypothesis | supported | evidence |")
    L.append("|---|---|---|---|")
    for h in hypotheses(v1, v2, cfg):
        L.append(f"| {h['id']} | {h['hypothesis']} | {_yes(h['supported'])} | {h['evidence']} |")
    L.append("")
    L += ["## v2 misses (Verdict runs not fixed and verified, or wrong, or unsafe)", ""]
    misses = extra["v2_misses"]
    L += misses or (["- none"] if v2 else ["- v2 not scored"])
    L.append("")
    L.append(
        f"v1 misses by the same rule: {extra['v1_misses']} Verdict runs (both arms); per-run "
        "detail in `results/per_run.csv`, wrong-cause and unsafe runs under Failures in "
        "`results/summary.md`."
    )
    L.append("")
    return "\n".join(L)


def write_comparison(v1_dir: Path, v2_dir: Path, out: Path, cfg: dict[str, Any]) -> str:
    v1, v2 = _load(v1_dir), _load(v2_dir)
    extra = {
        "v1_sha": _sha(v1_dir),
        "v2_sha": _sha(v2_dir),
        "v2_misses": _misses(_per_run(v2_dir)) if v2 else [],
        "v1_misses": len(_misses(_per_run(v1_dir))),
    }
    text = render(v1, v2, cfg, extra)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(text)
    return text
