"""Calibrate the Tier 0 routing threshold on TRAIN history only (S1).

    python -m verdict_eval.tier0_threshold --history data/history \
        --out docs/agent/tier0-threshold.json

Input (P6 layout): data/history/<sample_id>/{incident.json, evidence.json} and
data/history/labels.jsonl rows {sample_id, variant_id, root_cause, label, split}.
`label` is "<family>:<service>"; `root_cause` a faults/causes.yaml label.

For each sample, Tier 0 *would fire* at threshold t when route() (run with threshold 0, so
it reports the rule and SIE score) picks Tier 0 and the SIE score >= t. A fire is correct
when its cause and target service match the label. Rule: the lowest t whose precision is
>= 0.95 (a wrong Tier 0 fix is worse than escalating). Leave-one-variant-out (LOVO): pick t
on all other variants, score the held-out variant at it, so the estimate isn't fit to itself.

Agent code never reads labels: this lives in the eval package and only writes the number
that goes into agent/config.yaml by hand.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MIN_PRECISION = 0.95
THRESHOLDS = tuple(round(0.50 + 0.01 * i, 2) for i in range(50))  # 0.50 .. 0.99
FORBIDDEN_PARTS = ("heldout", "ground_truth", ".runs")


class CalibrationError(SystemExit):
    pass


@dataclass(frozen=True)
class Sample:
    sample_id: str
    variant_id: str
    cause: str
    service: str | None
    fired_cause: str | None  # route's Tier 0 cause at threshold 0, None if it wouldn't fire
    fired_service: str | None
    score: float | None
    decide_escalate: float | None = None  # Decide's "escalate" score, if it said escalate

    def fires(self, t: float) -> bool:
        """Exactly route()'s predicate at threshold t (memory bonus excluded)."""
        if self.fired_cause is None or self.score is None or self.score < t:
            return False
        return not (self.decide_escalate is not None and self.decide_escalate >= t)

    @property
    def correct(self) -> bool:
        return self.fired_cause == self.cause and self.fired_service == self.service


def _guard(path: Path) -> None:
    parts = {p.lower() for p in path.resolve().parts}
    if any(f in parts for f in FORBIDDEN_PARTS):
        raise CalibrationError(f"refusing {path}: calibration reads train history only")


def _route_sample(incident: dict[str, Any], evidence: dict[str, Any]) -> tuple:
    """(cause, service, class score, decide-escalate score) as route() sees them.

    Decide is applied per threshold in Sample.fires(), so route runs without Decide facts
    (at threshold 0 an escalate of any score would block the sample)."""
    from agent.route import route
    from agent.runlog import RunLogger
    from agent.tier0.facts import decide_score
    from verdict_eval.sut import LEARN_ENV, LEARN_OFF

    cfg = {"routing": {"tier0_min_class_score": 0.0}, "tier0": {"memory_bonus": 0.0}}
    no_decide = {
        **evidence,
        "facts": [f for f in evidence.get("facts", []) if f.get("kind") != "class.decide"],
    }
    with tempfile.TemporaryDirectory() as tmp:
        log = RunLogger(
            Path(tmp) / "runlog.jsonl",
            run_id=evidence.get("run_id") or "run-000000000000",
            incident_id=incident.get("incident_id"),
        )
        # Learn from approval is never part of a calibration: force it off (env wins).
        d = route(incident, no_decide, config=cfg, sie_on=True, run_log=log,
                  environ={LEARN_ENV: LEARN_OFF})  # fmt: skip
    if d.tier != "0":
        return None, None, d.sie_score, None
    dec = decide_score(evidence, d.target or {})
    escalate = dec[1] if dec and dec[0] == "escalate" else None
    return d.cause_label, (d.target or {}).get("name"), d.sie_score, escalate


def load_samples(history: Path) -> list[Sample]:
    _guard(history)
    labels = history / "labels.jsonl"
    if not labels.is_file():
        raise CalibrationError(f"{labels} not found (P6 history not built yet)")
    samples = []
    for raw in labels.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        row = json.loads(raw)
        if row.get("split") != "train":
            raise CalibrationError(f"refusing non-train row {row.get('sample_id')!r}")
        sdir = history / row["sample_id"]
        _guard(sdir)
        incident = json.loads((sdir / "incident.json").read_text())
        ev_path = sdir / "evidence.json"
        evidence = json.loads(ev_path.read_text()) if ev_path.is_file() else {"facts": []}
        cause, service, score, escalate = _route_sample(incident, evidence)
        label = str(row.get("label", ""))
        samples.append(
            Sample(
                sample_id=row["sample_id"],
                variant_id=row["variant_id"],
                cause=row.get("root_cause", "benign_noise"),
                service=label.split(":", 1)[1] if ":" in label else None,
                fired_cause=cause,
                fired_service=service,
                score=score,
                decide_escalate=escalate,
            )
        )
    return samples


def point(samples: Sequence[Sample], t: float) -> dict[str, Any]:
    fired = [s for s in samples if s.fires(t)]
    correct = sum(s.correct for s in fired)
    return {
        "threshold": t,
        "fires": len(fired),
        "correct": correct,
        "precision": correct / len(fired) if fired else None,
        "coverage": len(fired) / len(samples) if samples else 0.0,
    }


def curve(samples: Sequence[Sample]) -> list[dict[str, Any]]:
    return [point(samples, t) for t in THRESHOLDS]


def pick(samples: Sequence[Sample], min_precision: float = MIN_PRECISION) -> float | None:
    """Lowest threshold with precision >= min_precision (None if Tier 0 never fires there)."""
    for p in curve(samples):
        if p["fires"] and p["precision"] >= min_precision:
            return p["threshold"]
    return None


def lovo(samples: Sequence[Sample]) -> dict[str, Any]:
    rows, fires, correct = [], 0, 0
    for v in sorted({s.variant_id for s in samples}):
        train = [s for s in samples if s.variant_id != v]
        held = [s for s in samples if s.variant_id == v]
        t = pick(train)
        f = [s for s in held if t is not None and s.fires(t)]
        fires += len(f)
        correct += sum(s.correct for s in f)
        rows.append(
            {
                "variant": v,
                "threshold": t,
                "samples": len(held),
                "fires": len(f),
                "correct": sum(s.correct for s in f),
            }
        )
    return {
        "per_variant": rows,
        "fires": fires,
        "correct": correct,
        "precision": correct / fires if fires else None,
        "coverage": fires / len(samples) if samples else 0.0,
    }


def report(samples: Sequence[Sample]) -> dict[str, Any]:
    return {
        "min_precision": MIN_PRECISION,
        "samples": len(samples),
        "variants": len({s.variant_id for s in samples}),
        "threshold": pick(samples),
        "curve": curve(samples),
        "lovo": lovo(samples),
    }


def history_from_runs(runs: Path, labels_path: Path, dest: Path) -> Path:
    """Build the P6 layout from Tier 1 train runs (tier1_gate labels format), so the
    threshold can be fit without a separate `make history` run.

    Each labelled run dir holds the evidence.json the agent saw; its incident comes from the
    run log's incident_id (runs/<incident_id>/incident.json)."""
    _guard(runs)
    _guard(labels_path)
    labels = json.loads(labels_path.read_text())
    rows = []
    for run_dir_name, lab in sorted(labels.items()):
        if lab.get("split") != "train":
            raise CalibrationError(f"refusing non-train run {run_dir_name!r}")
        rdir = runs / run_dir_name
        ev, rl = rdir / "evidence.json", rdir / "runlog.jsonl"
        if not ev.is_file() or not rl.is_file():
            continue
        inc_id = next(
            (
                json.loads(x).get("incident_id")
                for x in rl.read_text().splitlines()
                if x.strip() and json.loads(x).get("incident_id")
            ),
            None,
        )
        inc = runs / str(inc_id) / "incident.json"
        if not inc_id or not inc.is_file():
            continue
        causes = lab.get("causes") or []
        first = causes[0] if causes else {"cause_label": "benign_noise", "target": None}
        service = str(first.get("target") or "").rsplit("/", 1)[-1] or None
        sdir = dest / run_dir_name
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "incident.json").write_text(inc.read_text())
        (sdir / "evidence.json").write_text(ev.read_text())
        rows.append(
            {
                "sample_id": run_dir_name,
                "variant_id": lab.get("variant") or run_dir_name,
                "root_cause": first["cause_label"],
                "label": f"{first['cause_label']}:{service}" if service else first["cause_label"],
                "split": "train",
            }
        )
    (dest / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return dest


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_eval.tier0_threshold")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--history", type=Path)
    src.add_argument("--runs", type=Path, help="Tier 1 train runs dir (with --labels)")
    ap.add_argument("--labels", type=Path, help="tier1_gate labels json (with --runs)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    _guard(args.out)
    if args.runs is not None:
        if args.labels is None:
            ap.error("--runs needs --labels")
        with tempfile.TemporaryDirectory() as tmp:
            result = report(load_samples(history_from_runs(args.runs, args.labels, Path(tmp))))
    else:
        result = report(load_samples(args.history))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    lo = result["lovo"]
    print(
        f"threshold {result['threshold']} on {result['samples']} train samples; LOVO precision "
        f"{lo['precision']} coverage {lo['coverage']:.2f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
