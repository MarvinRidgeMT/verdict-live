"""Wake every SIE job with one tiny uncached call: `uv run python -m verdict_demo.sie_warm`.

`make warm` runs this before the live final, so no case pays a cold start on stage
(GLiNER2.5-Decide takes about 2 minutes cold, so it goes first). Each call skips the SIE
disk cache (`sie.fresh()`) and carries a fresh nonce, so it reaches the model. Prints the
job, model, time and estimated cost; never the key. Needs the project venv (imports evidence).

Exit codes: 0 every job answered; 1 a job failed; 2 SIE off or SIE_API_KEY not set.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from collections.abc import Sequence

FIRST = ("decide",)  # slowest cold start first
DEFAULT_TIMEOUT_S = "300"  # SIE_TIMEOUT_S for this process: a cold Decide call exceeds 120 s


def order(jobs: Sequence[str]) -> list[str]:
    return [j for j in FIRST if j in jobs] + [j for j in jobs if j not in FIRST]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m verdict_demo.sie_warm")
    ap.add_argument("--jobs", default="", help="comma-separated jobs (default: all)")
    args = ap.parse_args(argv)
    os.environ.setdefault("SIE_TIMEOUT_S", DEFAULT_TIMEOUT_S)

    from evidence import config, sie, smoke  # noqa: PLC0415 (needs the project venv)

    config.load_dotenv()
    if not sie.available():
        print("SIE is off or SIE_API_KEY is not set (.env); nothing warmed", file=sys.stderr)
        return 2
    jobs = order([j for j in (args.jobs.split(",") if args.jobs else config.models()) if j])
    failed = 0
    with sie.fresh():
        for job in jobs:
            model = config.models()[job]["model"]
            before, started = sie.ledger_total(), time.perf_counter()
            try:
                _, call, _ = smoke._probe_spec(job)  # the smoke test's own one-call probe
                call(f"{smoke.LINE} [warm-up {uuid.uuid4().hex[:8]}]")
                status, detail = "ok", ""
            except Exception as exc:  # noqa: BLE001 (report every job; one failure is not fatal)
                status, detail, failed = "FAIL", f"{type(exc).__name__}: {exc}"[:200], failed + 1
            seconds = time.perf_counter() - started
            cost = sie.ledger_total() - before
            print(f"{status:4} {job:13} {model:42} {seconds:6.1f}s  ${cost:.6f}  {detail}")
            sys.stdout.flush()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
