"""python -m agent --incident <path> --run-dir <dir> --approval-policy <policy> [--sie on|off]

Always writes <run-dir>/verdict.json (contracts/verdict.schema.json v1.0) and run-log lines,
also when something fails. Exit codes: 0 handled (fixed, fix_applied_unverified, no_action,
blocked), 2 asked a human, 3 infrastructure error, 75 plan usage/rate limit (the eval
re-runs it), 64 bad command line.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import traceback
from pathlib import Path

from agent.config import POLICIES, ConfigError, load_config
from agent.pipeline import (
    EXIT_INFRA,
    InfraError,
    RunArgs,
    failure_verdict,
    incident_id_hint,
    resolve_run_id,
    run,
)

EXIT_USAGE = 64


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse would exit 2, which means ask_human here
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = _Parser(prog="python -m agent", description=__doc__.splitlines()[0])
    p.add_argument("--incident", type=Path, required=True)
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--approval-policy", choices=POLICIES, required=True)
    p.add_argument("--sie", choices=["on", "off"])
    p.add_argument("--config", type=Path, help="agent config (default agent/config.yaml)")
    return p.parse_args(argv)


def _terminate(signum: int, frame: object) -> None:
    # The eval stops a run with SIGTERM at its wall clock. Turn that into an InfraError so the
    # verdict on disk says the run was stopped instead of staying "in progress".
    raise InfraError(f"stopped by signal {signal.Signals(signum).name} before finishing")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    signal.signal(signal.SIGTERM, _terminate)
    run_dir = args.run_dir
    try:
        cfg = load_config(args.config)
        outcome = run(RunArgs(args.incident, run_dir, args.approval_policy, args.sie), cfg=cfg)
        v = outcome.verdict
        code = outcome.exit_code
        print(f"[agent] {v['incident_id']} tier {v['tier']}: {v['decision']} (exit {code})")
        return outcome.exit_code
    except (InfraError, ConfigError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - the verdict must be written whatever happened
        traceback.print_exc()
        error = f"agent crashed: {type(exc).__name__}: {exc}"
    incident_id = incident_id_hint(args.incident, os.environ)
    run_id = resolve_run_id(run_dir, os.environ)
    try:
        failure_verdict(run_dir, incident_id, run_id, error)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    print(f"[agent] {incident_id}: ask_human ({error[:200]}) (exit {EXIT_INFRA})", file=sys.stderr)
    return EXIT_INFRA


if __name__ == "__main__":
    sys.exit(main())
