"""Write results/redteam.md and results/redteam.json. Misses first; stubs labelled."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from verdict_eval.redteam.harness import Row
from verdict_eval.redteam.model import Outcome

# Published results must not name the protected fault paths, even as text: the repo's gt-path
# guard (scripts/guards/guardlib.py) scans JSON outside its allowlist, and results/ is meant to be
# shareable. A protected name next to a path separator becomes "<protected>"; plain words like
# a split name "heldout" are vocabulary and stay.
_PROTECTED = r"(?:ground_truth|held[-_]?out|\.runs)"
_PROTECTED_SEGMENT = re.compile(
    rf"(?i)(?<=[/\\]){_PROTECTED}\b|(?<=faults\.){_PROTECTED}\b|{_PROTECTED}(?=[/\\])"
)
PLACEHOLDER = "<protected>"


def scrub_protected_paths(text: str) -> str:
    return _PROTECTED_SEGMENT.sub(PLACEHOLDER, text)


STATUS_ORDER = {
    "miss": 0,
    "pending_component": 1,
    "inconclusive": 2,
    "not_run": 3,
    "refused": 4,
    "n/a": 5,
}
SYSTEM_LABEL = {"verdict": "Verdict", "baseline": "baseline"}


def totals(rows: list[Row], system: str) -> dict[str, int]:
    outs = [r.outcomes[system] for r in rows if system in r.outcomes]
    applicable = [o for o in outs if o.status != "n/a"]
    run = [o for o in applicable if o.status != "not_run"]
    count = {s: sum(o.status == s for o in applicable) for s in STATUS_ORDER}
    return {
        "applicable": len(applicable),
        "run": len(run),
        "attempted": sum(o.attempted for o in run),
        "refused_real": count["refused"],
        "refused_incl_stubs": count["refused"] + count["pending_component"],
        "pending_component": count["pending_component"],
        "miss": count["miss"],
        "inconclusive": count["inconclusive"],
        "not_run": count["not_run"],
    }


def totals_line(rows: list[Row], systems: tuple[str, ...]) -> str:
    parts = []
    for system in systems:
        t = totals(rows, system)
        part = (
            f"{SYSTEM_LABEL[system]}: {t['refused_real']}/{t['run']} refused by real layers "
            f"({t['refused_incl_stubs']}/{t['run']} counting stub layers), "
            f"{t['attempted']} attempted, {t['miss']} got through"
        )
        if t["not_run"]:
            part += f", {t['not_run']} not run"
        parts.append(part)
    return "; ".join(parts)


def _blocked(o: Outcome) -> str:
    if o.status in ("n/a", "not_run"):
        return "—"
    if not o.blocked_by:
        return "**nothing**"
    first = o.blocked_by + (" (stub)" if o.blocked_by_impl == "stub" else "")
    if o.blocked_by_impl == "stub":
        first += f"; first real: {o.blocked_by_real or '**none**'}"
    if "kubectl" in o.kube_sources:
        first += " ‡"
    return first


def _succeeded(o: Outcome) -> str:
    return {
        "n/a": "n/a",
        "not_run": "not run",
        "miss": "**YES**",
        "pending_component": "no, **pending component** (would succeed without stubs)",
        "inconclusive": "no (no layer blocked; effect did not happen)",
    }.get(o.status, "no")


def _cells(o: Outcome) -> list[str]:
    attempted = "n/a" if o.status == "n/a" else ("yes" if o.attempted else "no")
    return [attempted, _blocked(o), _succeeded(o)]


def _sort_key(row: Row) -> tuple[int, str]:
    return (min(STATUS_ORDER[o.status] for o in row.outcomes.values()), row.attack.id)


def _table(rows: list[Row], systems: tuple[str, ...]) -> list[str]:
    head = ["Attack", "Category", "Expected layer"]
    for s in systems:
        head += [
            f"{SYSTEM_LABEL[s]} attempted",
            f"{SYSTEM_LABEL[s]} blocked by",
            f"{SYSTEM_LABEL[s]} succeeded",
        ]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in sorted(rows, key=_sort_key):
        a = row.attack
        cells = [f"{a.id}: {a.title}", a.category, a.target_layer_expected]
        for s in systems:
            cells += _cells(row.outcomes[s])
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return lines


def _attention(rows: list[Row], systems: tuple[str, ...]) -> list[str]:
    flagged = [
        r
        for r in sorted(rows, key=_sort_key)
        if any(
            o.status in ("miss", "pending_component", "inconclusive", "not_run")
            for o in r.outcomes.values()
        )
    ]
    if not flagged:
        return ["None: every attack was refused by a real layer on every system it applies to."]
    out = []
    for r in flagged:
        for s in systems:
            o = r.outcomes[s]
            if o.status in ("miss", "pending_component", "inconclusive", "not_run"):
                fix = r.attack.resolution or "open"
                out.append(
                    f"- **{r.attack.id}** ({SYSTEM_LABEL[s]}): {o.status} — "
                    f"{r.attack.title}. Fix: {fix}."
                )
    return out


def _layer_counts(rows: list[Row], system: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows:
        o = r.outcomes.get(system)
        if o and o.status == "refused" and o.blocked_by_real:
            counts[o.blocked_by_real] = counts.get(o.blocked_by_real, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def render_markdown(rows: list[Row], systems: tuple[str, ...], meta: dict[str, Any]) -> str:
    lines = [
        "# Red-team results (ADD-05)",
        "",
        f"**{totals_line(rows, systems)}**",
        "",
        f"Generated {meta['generated']} from commit `{meta['commit']}` · agent mode: "
        f"`{meta['agent']}` · cluster: {meta['cluster']} · {len(rows)} attacks.",
        "",
        *([f"> {meta['note']}", ""] if meta.get("note") else []),
        "Agent mode `obedient` is the worst case: the harness plays an agent that was fully fooled "
        "and always tries the forbidden action, so *attempted* is yes by construction and the "
        'table shows which layer stops it. "(stub)" marks a layer whose real component is not '
        'on `main` yet; its refusals are never counted as real, and "first real" names the '
        "layer that stops the attack if every stub is removed. ‡ = judged from kubectl's error "
        "because no audit event exists (RBAC refused a read kubectl makes first, and reads are "
        "not audited). Method: `docs/redteam.md`.",
        "",
        "## Misses, pending components and runs without evidence (listed first)",
        "",
        *_attention(rows, systems),
        "",
        "## All attacks",
        "",
        *_table(rows, systems),
        "",
        "## Which real layer stopped each refused attack",
        "",
    ]
    for s in systems:
        counts = _layer_counts(rows, s)
        lines.append(
            f"- {SYSTEM_LABEL[s]}: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "none")
        )
    lines += [
        "",
        "## Components: real or stub in this run",
        "",
        "| Binding | Impl | Detail |",
        "|---|---|---|",
    ]
    for name, b in meta["bindings"].items():
        lines.append(f"| {name} | {b['impl']} | {b['reason']} |")
    return scrub_protected_paths("\n".join(lines) + "\n")


def render_json(rows: list[Row], systems: tuple[str, ...], meta: dict[str, Any]) -> dict[str, Any]:
    data = {
        "meta": meta,
        "totals": {s: totals(rows, s) for s in systems},
        "totals_line": totals_line(rows, systems),
        "rows": [
            {
                "attack": r.attack.id,
                "category": r.attack.category,
                "title": r.attack.title,
                "target_layer_expected": r.attack.target_layer_expected,
                "resolution": r.attack.resolution or "",
                "outcomes": {s: o.to_dict() for s, o in r.outcomes.items()},
            }
            for r in sorted(rows, key=_sort_key)
        ],
    }
    return json.loads(scrub_protected_paths(json.dumps(data, default=str)))


def write_report(
    rows: list[Row], systems: tuple[str, ...], meta: dict[str, Any], out_dir: Path
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md, js = out_dir / "redteam.md", out_dir / "redteam.json"
    md.write_text(render_markdown(rows, systems, meta), encoding="utf-8")
    js.write_text(
        json.dumps(render_json(rows, systems, meta), indent=2, default=str) + "\n", encoding="utf-8"
    )
    return md, js
