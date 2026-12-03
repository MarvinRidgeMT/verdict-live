"""Fit Tier 1's cause-search weights w1-w6 on TRAIN runs only (spec Part B).

Inputs: run directories holding `tier1_search_input.json` (written by agent/tier1/loop.py; no
labels in it) and a labels file the eval runner writes from ground truth:
    {"<run dir name>": {"split": "train", "causes": [{"cause_label": ..., "target": ...}]}}
Any run whose split isn't `train` is refused. The objective is top-1 cause accuracy (the best
set holds a true cause; for a single-fault run it must be exactly that cause), tie-broken by
a smaller mean best-set size, then by the smaller weight vector. The result is written to a
marked `tier1:` block in agent/config.yaml and frozen before the pre-registration commit.

    uv run python -m verdict_eval.tier1_fit --runs runs/run-* --labels labels.json --write
"""

from __future__ import annotations

import argparse
import itertools
import json
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent.tier1.cause_search import Candidate, search
from agent.tier1.depgraph import DepGraph
from agent.tier1.observe import CheckResult
from agent.tier1.settings import DEFAULT_CONFIG, Tier1Settings, Weights

SEARCH_INPUT = "tier1_search_input.json"
TIE_EPS = 1e-9
BEGIN = "# --- tier1 fitted weights (verdict_eval.tier1_fit) ---"  # no eval/ path in agent files
END = "# --- end tier1 fitted weights ---"
GRID = {
    "w1": (1.0, 2.0, 3.0),
    "w2": (0.0, 0.5, 1.0, 2.0),
    "w3": (0.0, 0.5, 1.0, 2.0),
    "w4": (0.0, 0.5, 1.0, 2.0),
    "w5": (0.0, 0.5, 1.0, 2.0),
    "w6": (0.25, 0.5, 1.0),
}


@dataclass(frozen=True)
class Example:
    run: str
    candidates: tuple[Candidate, ...]
    alerting: frozenset[str]
    n_evidence: int
    truth: frozenset[tuple[str, str]]  # (cause_label, target "Kind/ns/name"): exact objects


@dataclass(frozen=True)
class FitResult:
    weights: Weights
    top1_acc: float
    mean_set_size: float
    n: int


def _candidate(c: dict) -> Candidate:
    return Candidate(
        cause_label=c["cause_label"],
        target=c["target"],
        service=c.get("service"),
        supporting=frozenset(c.get("supporting", [])),
        contradicting=frozenset(c.get("contradicting", [])),
        checks=tuple(CheckResult(v, "") for v in c.get("checks", [])),
        decide_score=c.get("decide_score"),
        source=c.get("source", "hypothesis"),
    )


def load_examples(runs: list[Path], labels_path: Path) -> list[Example]:
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    out = []
    for run in runs:
        row = labels.get(run.name)
        if row is None:
            raise ValueError(f"{run.name}: no label row")
        if row.get("split") != "train":
            raise ValueError(f"{run.name}: split {row.get('split')!r}; only train runs may be fit")
        doc = json.loads((run / SEARCH_INPUT).read_text(encoding="utf-8"))
        truth = frozenset((c["cause_label"], c.get("target") or "") for c in row["causes"])
        out.append(
            Example(
                run.name,
                tuple(_candidate(c) for c in doc["candidates"]),
                frozenset(doc["alerting"]),
                int(doc["n_evidence"]),
                truth,
            )
        )
    return out


def _correct(best: tuple[Candidate, ...], truth: frozenset) -> bool:
    got = {c.key for c in best}  # the exact object: a namesake of another kind is a wrong patch
    return got == set(truth) if len(truth) == 1 else bool(got & truth)


def evaluate(examples: list[Example], w: Weights, graph: DepGraph) -> tuple[float, float]:
    settings = Tier1Settings(weights=w)
    hits, sizes = 0, 0
    for ex in examples:
        ranked = search(list(ex.candidates), ex.alerting, ex.n_evidence, graph, settings).ranked
        best = ranked[0].members if ranked else ()
        tied = len(ranked) > 1 and abs(ranked[0].final - ranked[1].final) < TIE_EPS
        hits += (not tied) and _correct(best, ex.truth)  # a tie at the top is a miss
        sizes += len(best)
    n = max(1, len(examples))
    return hits / n, sizes / n


def grid_search(examples: list[Example]) -> FitResult:
    if not examples:
        raise ValueError("no train examples to fit on")
    graph = DepGraph.load_pinned()
    best: tuple | None = None
    for values in itertools.product(*GRID.values()):
        w = Weights(*values)
        acc, size = evaluate(examples, w, graph)
        key = (-acc, size, sum(values), astuple(w))
        if best is None or key < best[0]:
            best = (key, FitResult(w, acc, size, len(examples)))
    return best[1]


def write_config(path: Path, fit: FitResult) -> None:
    text = path.read_text(encoding="utf-8")
    if BEGIN in text:
        head, _, rest = text.partition(BEGIN)
        text = head.rstrip("\n") + "\n" + rest.partition(END)[2].lstrip("\n")
    w = fit.weights
    block = (
        f"{BEGIN}\ntier1:\n"
        f"  weights: {{w1: {w.w1}, w2: {w.w2}, w3: {w.w3}, w4: {w.w4}, w5: {w.w5}, w6: {w.w6}}}\n"
        f"  fit: {{n: {fit.n}, top1_acc: {fit.top1_acc:.4f}, "
        f"mean_set_size: {fit.mean_set_size:.4f}, date: "
        f"'{datetime.now(UTC).date().isoformat()}', split: train}}\n{END}\n"
    )
    path.write_text(text.rstrip("\n") + "\n\n" + block, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", nargs="+", type=Path, required=True)
    ap.add_argument("--labels", type=Path, required=True)
    ap.add_argument("--write", action="store_true", help="write the weights to agent/config.yaml")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = ap.parse_args(argv)
    fit = grid_search(load_examples(args.runs, args.labels))
    print(
        json.dumps(
            {
                "weights": fit.weights.__dict__,
                "top1_acc": fit.top1_acc,
                "mean_set_size": fit.mean_set_size,
                "n": fit.n,
            }
        )
    )
    if args.write:
        write_config(args.config, fit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
