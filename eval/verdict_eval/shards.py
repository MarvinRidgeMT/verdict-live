"""Split an eval across machines by variant (M1).

Every run of a variant (all systems, all repeats) happens on one machine, so the intervals,
which are clustered by variant, are unaffected. The plan file holds opaque variant ids only
(held-out ids look like `hx-08891d`), never families, fault names or causes; it is committed
with the pre-registration.
"""

from __future__ import annotations

import hashlib
import json
import random
import string
from collections import defaultdict
from pathlib import Path
from typing import Any

from verdict_eval.budget import per_run_seconds
from verdict_eval.config import ConfigError
from verdict_eval.models import Variant

PLAN_VERSION = 1


def machine_names(count: int) -> list[str]:
    if not 1 <= count <= len(string.ascii_uppercase):
        raise ValueError(f"machines must be 1-26, not {count}")
    return list(string.ascii_uppercase[:count])


def variant_seconds(cfg: dict[str, Any], v: Variant) -> float:
    """Expected wall-clock for every run of one variant: headline systems x N plus the
    ablation (Verdict with SIE off) x N_ablation."""
    ev = cfg["eval"]
    head = sum(per_run_seconds(cfg, s, v.family) for s in ("verdict", "baseline"))
    abl = per_run_seconds(cfg, "verdict_sie_off", v.family)
    return head * int(ev["n_repeats"]) + abl * int(ev["n_repeats_ablation"])


def plan_shards(
    variants: list[Variant],
    machines: int,
    seed: int,
    cfg: dict[str, Any],
    split: str,
    whole_families: bool = False,
    weights: list[float] | None = None,
) -> dict[str, Any]:
    """Assign variants to machines, deterministically from `seed`.

    Families are visited in a seeded order. Within a family (variants in a seeded order),
    each variant goes to the machine holding the fewest variants of that family so far, ties
    to the machine with the least expected load: no family sits wholly on one machine when it
    has two or more variants, and total load stays within about one variant of balanced.

    `weights` (one per machine, measured relative speed: 1.0 = as fast as the budget assumes,
    0.8 = runs take 25% longer, e.g. a cluster slot sharing a laptop with others) divide each
    machine's load, so slower machines get proportionally less. Without weights the plan is
    exactly the unweighted one (no `weights` key)."""
    names = machine_names(machines)
    if weights is not None:
        if len(weights) != machines or not all(0 < w < float("inf") for w in weights):
            raise ValueError(f"need {machines} positive weights, got {weights}")
    speed = dict(zip(names, weights or [1.0] * machines, strict=True))
    rng = random.Random(seed)
    by_family: dict[str, list[Variant]] = defaultdict(list)
    for v in sorted(variants, key=lambda v: v.id):
        by_family[v.family].append(v)
    families = sorted(by_family)
    rng.shuffle(families)
    load = dict.fromkeys(names, 0.0)
    assignment: dict[str, list[str]] = {m: [] for m in names}
    if whole_families:
        # Whole families on one machine (fault timing differs by machine, Dec 2): biggest
        # family first to the least-loaded machine.
        cost = {f: sum(variant_seconds(cfg, v) for v in by_family[f]) for f in families}
        for fam in sorted(families, key=lambda f: (-cost[f], families.index(f))):
            m = min(names, key=lambda n: (load[n] / speed[n], names.index(n)))
            assignment[m].extend(v.id for v in by_family[fam])
            load[m] += cost[fam]
        families = []
    for fam in families:
        members = list(by_family[fam])
        rng.shuffle(members)
        count = dict.fromkeys(names, 0)
        for v in members:
            m = min(names, key=lambda n: (count[n] / speed[n], load[n] / speed[n], names.index(n)))
            assignment[m].append(v.id)
            count[m] += 1
            load[m] += variant_seconds(cfg, v)
    plan = {
        "version": PLAN_VERSION,
        "split": split,
        "seed": seed,
        "n_repeats": int(cfg["eval"]["n_repeats"]),
        "n_repeats_ablation": int(cfg["eval"]["n_repeats_ablation"]),
        "machines": names,
        "by_family": whole_families,
        "assignment": {m: sorted(ids) for m, ids in assignment.items()},
        "expected_hours": {m: round(load[m] / speed[m] / 3600, 2) for m in names},
    }
    if weights is not None:
        plan["weights"] = dict(speed)
    return plan


def write_plan(plan: dict[str, Any], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")


def shard_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_shard(path: str | Path) -> dict[str, Any]:
    """Read and check a shard plan: every variant on exactly one machine."""
    try:
        plan = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read shard plan {path}: {exc}") from exc
    if plan.get("version") != PLAN_VERSION or not isinstance(plan.get("assignment"), dict):
        raise ConfigError(f"{path} is not a version-{PLAN_VERSION} shard plan")
    seen: dict[str, str] = {}
    for m, ids in plan["assignment"].items():
        for vid in ids:
            if vid in seen:
                raise ConfigError(f"{path}: variant {vid} is on machines {seen[vid]} and {m}")
            seen[vid] = m
    return plan


def parse_shard_arg(arg: str) -> tuple[Path, str]:
    """`FILE:X` -> (FILE, X)."""
    path, sep, machine = arg.rpartition(":")
    if not sep or not path or not machine:
        raise ConfigError(f"--shard must look like FILE:MACHINE, not {arg!r}")
    return Path(path), machine


def shard_variants(plan: dict[str, Any], machine: str) -> set[str]:
    if machine not in plan["assignment"]:
        raise ConfigError(f"machine {machine!r} is not in the shard plan {plan['machines']}")
    return set(plan["assignment"][machine])


def check_shard_matches(
    plan: dict[str, Any], *, split: str, seed: int, variant_ids: set[str]
) -> list[str]:
    """Why this run's arguments don't match the shard plan (empty when they do). The run
    order is the full plan's order filtered to one machine, so the whole variant set and
    the seed must be the planned ones."""
    problems = []
    if plan.get("split") != split:
        problems.append(f"shard plan is for split {plan.get('split')!r}, run is {split!r}")
    if int(plan.get("seed", -1)) != int(seed):
        problems.append(f"shard plan seed {plan.get('seed')} differs from run seed {seed}")
    planned = {vid for ids in plan["assignment"].values() for vid in ids}
    if planned != variant_ids:
        missing, extra = sorted(planned - variant_ids), sorted(variant_ids - planned)
        problems.append(
            f"variants differ from the shard plan (not available here: {missing[:5]}, "
            f"not in the plan: {extra[:5]})"
        )
    return problems


__all__ = [
    "check_shard_matches",
    "load_shard",
    "machine_names",
    "parse_shard_arg",
    "plan_shards",
    "shard_sha256",
    "shard_variants",
    "variant_seconds",
    "write_plan",
]
