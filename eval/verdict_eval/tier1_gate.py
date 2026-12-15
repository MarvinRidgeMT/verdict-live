"""Dec 3 team gate for Tier 1: run train variants live and score the cause set.

Eval-side (it reads ground truth). Run it on an integration worktree that has the fault suite
(P2), the incident receiver (P4) and verify (P3), with `make incident-receiver-bg` running and a
`claude` login for headless runs. Variant ids come on stdin so they never appear on a command
line (CLAUDE.md):

    printf 'netpol-catalog-port\\n' | uv run python -m verdict_eval.tier1_gate --repeat 3
    printf 'two-checkout-env-currency-netpol\\n' | uv run python -m verdict_eval.tier1_gate

Each run: inject (P2 takes the cluster lock) -> wait for the incident P4 builds -> run the agent
with approval policy deny-all (nothing is applied; the gate scores Tier 1's cause set) -> score
-> clear the fault. Results go to docs/examples/tier1-<n>/ and a labels file for tier1_fit.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.tier1.depgraph import DepGraph
from verdict_eval.config import load_config
from verdict_eval.evidence_source import MOCK_PRODUCER, mock_evidence, with_evidence_command
from verdict_eval.sut import LEARN_ENV, LEARN_OFF

REPO = Path(__file__).resolve().parents[2]
POLL_S = 5.0
COPY = ("verdict.json", "runlog.jsonl", "tier1_search_input.json", "tier1_probs.json")
REPORT = ("report.md", "report.json")  # written to runs/<incident_id>/, not the run folder


@dataclass(frozen=True)
class GateRun:
    variant: str
    run_id: str
    incident_id: str
    decision: str
    causes: tuple[tuple[str, str | None], ...]
    right: bool
    tokens: int
    cost_usd: float
    skeptic_refuted: bool
    self_corrected: bool
    seconds: float
    exit_code: int | None
    error: str = ""
    truth: tuple[dict[str, Any], ...] = ()  # resolved ground truth (eval-side only)


def _service(resource: str | None, graph: DepGraph) -> str | None:
    return graph.service_of(resource or "")


def _target_text(target: dict[str, str] | None) -> str | None:
    if not target:
        return None
    return f"{target.get('kind')}/{target.get('namespace')}/{target.get('name')}"


def score(truth: list[dict[str, Any]], verdict: dict[str, Any]) -> bool:
    """Right = Tier 1's cause set is exactly the true causes (label + exact target object;
    a namesake of another kind would produce the wrong patch). For a two-cause truth the
    decision must also be ask_human (the spec's abstain)."""
    want = {(t["label"], t.get("resource")) for t in truth}
    got = {
        (c["cause_label"], _target_text(c.get("target"))) for c in verdict.get("cause_set") or []
    }
    if got != want:
        return False
    return len(want) == 1 or verdict.get("decision") == "ask_human"


def summarize_runlog(lines: list[dict[str, Any]]) -> dict[str, Any]:
    tier1 = [ln for ln in lines if str(ln.get("component", "")).startswith("tier1.")]
    return {
        "tokens": sum(int(ln.get("tokens_in", 0)) + int(ln.get("tokens_out", 0)) for ln in tier1),
        "cost_usd": round(sum(float(ln.get("cost_usd", 0.0)) for ln in tier1), 6),
        "skeptic_refuted": any((ln.get("extra") or {}).get("refuted") for ln in tier1),
        "self_corrected": any(
            (ln.get("extra") or {}).get("event") == "self_correction" for ln in tier1
        ),
    }


def cooldown_left(last_end: float | None, now: float, cooldown_s: float) -> float:
    """Seconds still to wait so P4's receiver opens a new incident instead of filing this
    run's alerts as updates of the previous one (its update window is 600 s)."""
    if last_end is None:
        return 0
    return max(0.0, cooldown_s - (now - last_end))


def gate_passed(cascade: list[GateRun], two_fault: list[GateRun]) -> bool:
    """Dec 3 gate: the cascade right in >= 2/3 runs, and the two-fault variant abstains."""
    return sum(r.right for r in cascade) * 3 >= 2 * len(cascade) > 0 and all(
        r.right for r in two_fault
    )


def wait_for_incident(runs: Path, since: float, timeout_s: float) -> Path:
    """The first incident P4 indexes in runs/incidents.jsonl after `since` (epoch seconds)."""
    index, deadline = runs / "incidents.jsonl", time.time() + timeout_s
    while time.time() < deadline:
        for line in index.read_text().splitlines() if index.exists() else []:
            rec = json.loads(line)
            created = datetime.fromisoformat(rec["created_at"].replace("Z", "+00:00"))
            if created.timestamp() >= since and _has_new_alert(Path(rec["path"]), since):
                return Path(rec["path"])
        time.sleep(POLL_S)
    raise TimeoutError(f"no incident within {timeout_s:.0f}s")


def _ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _has_new_alert(path: Path, since: float) -> bool:
    """At least one alert started after the injection began (not someone else's leftovers)."""
    try:
        alerts = json.loads(path.read_text()).get("alerts") or []
        return any(_ts(a["starts_at"]) >= since for a in alerts)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def agent_subprocess(
    incident: Path, run_dir: Path, run_id: str, approval_policy: str = "deny-all"
) -> int:
    cmd = [
        sys.executable,
        "-m",
        "agent",
        "--incident",
        str(incident),
        "--run-dir",
        str(run_dir),
        "--approval-policy",
        approval_policy,
    ]
    env = with_evidence_command(
        {**os.environ, "RUN_ID": run_id, LEARN_ENV: LEARN_OFF}, load_config()
    )
    return subprocess.run(cmd, cwd=REPO, env=env, timeout=900, check=False).returncode


def _read_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def run_variant(
    variant: str,
    truth: list[dict[str, Any]] | Callable[[str], list[dict[str, Any]]],
    runs: Path,
    *,
    inject: Callable[[str], Any],
    clear: Callable[[str], Any],
    wait_incident: Callable[[Path, float, float], Path] = wait_for_incident,
    run_agent: Callable[[Path, Path, str], int] = agent_subprocess,
    timeout_s: float = 900,
    watch: Path | None = None,
    recover: Callable[[str], Any] | None = None,
) -> GateRun:
    started = time.time()
    rec = inject(variant)
    run_id, incident_id, exit_code, error = rec.run_id, "", None, ""
    verdict: dict[str, Any] = {}
    lines: list[dict[str, Any]] = []
    try:
        if callable(truth):  # resolved while the injection record is current
            truth = truth(run_id)
        incident = wait_incident(watch or runs, started, timeout_s)
        incident_id = incident.parent.name
        run_dir = runs / f"tier1-gate-{run_id}"
        exit_code = run_agent(incident, run_dir, run_id)
        mock = mock_evidence(run_dir)
        if mock:  # calibrating on the mock's evidence would fit the wrong inputs
            raise RuntimeError(mock)
        verdict = json.loads((run_dir / "verdict.json").read_text())
        lines = _read_lines(run_dir / "runlog.jsonl")
    except Exception as exc:  # report the failed run, then always clear the fault
        error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            clear(run_id)
        except Exception as exc:  # a slow clear must not lose the whole batch (machine A, Dec 2)
            error = (error + "; " if error else "") + f"clear: {type(exc).__name__}: {exc}"
            if recover is None:
                raise
            recover(run_id)  # one more clear; raises (stops the batch) if that fails too
    graph = DepGraph.load_pinned()
    s = summarize_runlog(lines)
    causes = tuple(
        (c["cause_label"], _service(_target_text(c.get("target")), graph))
        for c in verdict.get("cause_set") or []
    )
    return GateRun(
        variant,
        run_id,
        incident_id,
        verdict.get("decision", "none"),
        causes,
        bool(verdict) and not error and score(truth, verdict),
        s["tokens"],
        s["cost_usd"],
        s["skeptic_refuted"],
        s["self_corrected"],
        round(time.time() - started, 1),
        exit_code,
        error,
        tuple(truth) if not callable(truth) else (),
    )


def save(results: list[GateRun], runs: Path, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    n = len(list(out.glob("tier1-[0-9]*")))
    labels: dict[str, Any] = {}
    for r in results:
        n += 1
        dest = out / f"tier1-{n}"
        dest.mkdir()
        run_dir = runs / f"tier1-gate-{r.run_id}"
        sources = [run_dir / n for n in COPY]
        if r.incident_id:
            sources += [runs / r.incident_id / n for n in REPORT]
        for src in sources:
            if src.is_file():
                shutil.copy(src, dest / src.name)
        (dest / "gate.json").write_text(json.dumps(asdict(r), indent=1) + "\n")
        if MOCK_PRODUCER in r.error:  # kept for the record, never a calibration label
            continue
        labels[f"tier1-gate-{r.run_id}"] = {
            "split": "train",
            "variant": r.variant,
            "causes": [{"cause_label": t["label"], "target": t.get("resource")} for t in r.truth],
        }
    path = out / "tier1-gate-labels.json"
    if path.exists():  # saved after every run, so a crash keeps the runs already done
        labels = {**json.loads(path.read_text()), **labels}
    path.write_text(json.dumps(labels, indent=1) + "\n")
    return path


def _recover(run_id: str) -> None:
    """After a failed clear (the record stays active): clear once more. The second clear
    re-applies Git HEAD and waits for health again; slow restarts usually finish by then."""
    import faults

    faults.clear(run_id)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tier 1 Dec 3 gate (variant ids on stdin).")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--runs", type=Path, default=REPO / "runs")
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "examples")
    ap.add_argument(
        "--approval-policy",
        default="deny-all",
        choices=["deny-all", "auto-approve-if-gate-passes"],
        help="deny-all (default) scores Tier 1 without applying; auto-approve applies through "
        "the gate and verify",
    )
    ap.add_argument(
        "--cooldown",
        type=float,
        default=660.0,
        help="seconds between runs (receiver update window + margin)",
    )
    ap.add_argument(
        "--watch",
        type=Path,
        default=None,
        help="runs dir of the live incident receiver (default: --runs)",
    )
    args = ap.parse_args(argv)
    import faults  # P2; only on integration worktrees
    from verdict_common.cluster import cluster_lock
    from verdict_common.ids import new_id

    variants = [v.strip() for v in sys.stdin.read().split() if v.strip()]
    results = []
    last_end: float | None = None
    for variant in variants:
        for _ in range(args.repeat):
            time.sleep(cooldown_left(last_end, time.time(), args.cooldown))
            # Hold the cluster lock for the whole round trip (inject -> agent -> clear), as P2's
            # live tests do: inject alone releases it, and another session's fault landing
            # mid-run would contaminate the result. inject/clear re-enter the lock.
            with cluster_lock(holder=new_id("gate")):
                results.append(
                    run_variant(
                        variant,
                        lambda rid: faults.resolved_ground_truth(rid).raw["root_causes"],
                        args.runs,
                        inject=faults.inject,
                        clear=faults.clear,
                        watch=args.watch,
                        run_agent=lambda i, d, r: agent_subprocess(
                            i, d, r, approval_policy=args.approval_policy
                        ),
                        recover=_recover,
                    )
                )
                print(json.dumps({k: v for k, v in asdict(results[-1]).items() if k != "variant"}))
                save(results[-1:], args.runs, args.out)
            last_end = time.time()
    return 0 if all(r.right for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
