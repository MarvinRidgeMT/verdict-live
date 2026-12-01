"""Live no-op proof: inject one train variant per family, fix nothing, run its contract.

With the default window (120 s) and timeout (600 s), a no-op must fail every family's
contract, except `benign_noise`, where doing nothing is the right answer and the contract
must pass. Needs kind-verdict, `make kubeconfigs`, and P2's `faults` package; about 12
minutes per family, so run it on its own:

    RUN_LIVE=1 uv run pytest verify/tests/test_noop_live.py -v

One JSON line per family is appended to `runs/noop-live.jsonl`.

Each family holds the cluster lock from snapshot to clear (`locked_cluster`), so no other
session's `make sync` or test can change the cluster in the middle of a measurement; the
injector re-enters the same lock. Seen live: another session's sync put a ConfigMap fault
back to healthy halfway through a run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from verify import config

pytestmark = pytest.mark.live
faults = pytest.importorskip("faults", reason="P2's faults package is not on this branch")

# One train variant per family (train ids and ground truth are public; held-out never here).
VARIANTS = {
    "oom": "oom-cart-fast",
    "crashloop_env": "env-frontend-checkout-addr",
    "bad_probe": "probe-cart-ready-port",
    "stuck_rollout": "rollout-payment-tag",
    "netpol_cascade": "netpol-currency-checkout-only",
    "latency": "lat-catalog-delay",
    "configmap_typo": "cm-cart-port",
    "wrong_selector": "sel-catalog-canary",
    "benign_noise": "benign-ads-cpu-a",
    "two_faults": "two-cart-oom-catalog-delay",
}
NOOP_SHOULD_PASS = frozenset({"benign_noise"})


@pytest.mark.parametrize("family", sorted(VARIANTS))
def test_noop_after_injection(family: str, locked_cluster: None) -> None:
    from verdict_common.ids import new_id
    from verify import run, write_snapshot

    incident_id = new_id("inc")
    contract = family  # contract ids are the family names (verify/contracts.yaml)
    line: dict = {"family": family, "contract": contract, "incident_id": incident_id}
    try:
        write_snapshot(config.run_dir(incident_id) / "snapshot.json")
        rec = faults.inject(VARIANTS[family])
        try:
            gt = faults.resolved_ground_truth(rec.run_id)
            targets = tuple(c.resource for c in gt.root_causes if "/" in c.resource)
            result = run(contract, incident_id, targets)
        finally:
            faults.clear(rec.run_id)
        line |= {
            "pass": result.passed,
            "failed_checks": result.failed_checks,
            "reason": result.reason,
        }
    except Exception as exc:
        line["error"] = f"{type(exc).__name__}: {exc}"[:2000]
        raise
    finally:
        line["at"] = datetime.now(UTC).isoformat(timespec="seconds")
        with (config.runs_dir() / "noop-live.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    if family in NOOP_SHOULD_PASS:
        assert result.passed, f"{family}: doing nothing should pass: {result.reason}"
    else:
        assert not result.passed, f"{family}: a no-op passed its contract"
