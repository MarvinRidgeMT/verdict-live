"""Live checks for the SIE jobs (needs SIE_API_KEY). Not run in CI.

    python -m evidence.smoke                 # one tiny call per job, prints model, latency, cost
    python -m evidence.smoke --jobs embed,rerank
    python -m evidence.smoke cost            # ledger totals per job
    python -m evidence.smoke decide          # decide questions on the example incident

A job that fails prints its error and the smoke run exits 1; fix the model id in
evidence/models.yaml (and set verified: true once it passes).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from evidence import config, decide, sie
from evidence.config import REPO_ROOT

LINE = (
    "Unhandled exception. System.OutOfMemoryException: "
    "Exception of type 'System.OutOfMemoryException' was thrown."
)


def _probe(job: str) -> str:
    spec = config.models()[job]
    call = spec["call"]
    if call == "encode":
        r = sie.encode(job, [LINE])
        return f"keys={sorted(r[0])}" + (
            f" dense_dim={len(r[0]['dense'])}" if r[0].get("dense") else ""
        )
    if call == "score":
        r = sie.score(job, "container killed out of memory", [LINE, "user logged in"])
        return f"top={r[0]['index']} scores={[round(e['score'], 3) for e in r]}"
    if call == "extract":
        labels = (
            list(config.cause_descriptions().values())[:4]
            if job == "classify"
            else ["exception_type", "error_message"]
        )
        r = sie.extract(job, [LINE], labels=labels)
        return json.dumps(r[0])[:200]
    if call == "system_one":
        r = sie.decide(
            job,
            f"- {LINE}",
            {"q": {"type": "noul", "instructions": "Did a container run out of memory?"}},
        )
        return json.dumps(r)[:200]
    if call == "generate":
        return repr(sie.generate(job, "Say OK.", max_new_tokens=4))[:200]
    return f"unknown call {call}"


def cmd_jobs(jobs: list[str]) -> int:
    config.load_dotenv()
    bad = 0
    for job in jobs:
        before, t0 = sie.ledger_total(), time.perf_counter()
        try:
            detail = _probe(job)
            status = "ok"
        except sie.SieError as exc:
            detail, status, bad = str(exc)[:200], "FAIL", bad + 1
        cost = sie.ledger_total() - before
        print(
            f"{status:4} {job:13} {config.models()[job]['model']:42} "
            f"{(time.perf_counter() - t0) * 1000:7.0f} ms  ${cost:.6f}  {detail}"
        )
    print(f"ledger total ${sie.ledger_total():.4f} of SIE_MAX_USD ${config.settings().max_usd}")
    return 1 if bad else 0


def cmd_cost() -> int:
    rows = sie.ledger_summary()
    for job, r in sorted(rows.items()):
        print(
            f"{job:55} calls={int(r['calls']):5}  units={int(r['units']):9}  "
            f"${r['cost_usd_est']:.4f}"
        )
    print(f"total ${sie.ledger_total():.4f}")
    return 0


def cmd_decide() -> int:
    from evidence import pipeline  # noqa: PLC0415
    from verdict_common.ids import new_id  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        doc = pipeline.build(
            REPO_ROOT / "docs/examples/oom-train/incident.json",
            Path(tmp),
            run_id=new_id("run"),
            write_runlog=False,
            memory_k=0,
        )
    print(json.dumps(doc["extra"]["decide"], indent=1))
    print(f"questions file: {decide.QUESTIONS_PATH}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evidence.smoke")
    ap.add_argument("cmd", nargs="?", default="jobs", choices=["jobs", "cost", "decide"])
    ap.add_argument("--jobs", default=",".join(j for j in config.models() if j != "guard_second"))
    args = ap.parse_args(argv)
    if args.cmd == "cost":
        return cmd_cost()
    if args.cmd == "decide":
        return cmd_decide()
    return cmd_jobs([j for j in args.jobs.split(",") if j])


if __name__ == "__main__":
    sys.exit(main())
