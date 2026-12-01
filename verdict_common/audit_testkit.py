"""Build a runs/ tree exactly the way the platform writes it (chained run log, signed
verify.json). Used by the audit-chain tests and by the ADD-05 red team's forgery attacks."""

from pathlib import Path

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest
from verdict_common.signing import write_signed_json

LINES_PER_RUN = 6


def runlog_fields(i: int = 0) -> dict:
    return {
        "run_id": "run-0123456789ab",
        "incident_id": "inc-0123456789ab",
        "component": "verify",
        "tier": "platform",
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "latency_ms": 1.0 + i,
        "tool": "verify.run",
        "args_digest": args_digest({"i": i}),
        "ok": True,
        "result_summary": f"call {i}",
        "evidence_id": new_id("ev"),
    }


def verify_doc(passed: bool = True, incident: str = "inc-0123456789ab") -> dict:
    return {
        "schema_version": "0.1",
        "incident_id": incident,
        "contract": "pod_stable_and_slo",
        "pass": passed,
        "started": "2026-12-01T10:00:00.000Z",
        "ended": "2026-12-01T10:02:00.000Z",
        "checks": [{"name": "ready", "pass": passed, "observed": 1, "threshold": 1, "detail": ""}],
    }


def make_run(runs: Path, name: str, lines: int = LINES_PER_RUN, passed: bool = True) -> Path:
    """runs/<name>/ with a chained runlog.jsonl and a signed verify.json; returns the log."""
    log = runs / name / "runlog.jsonl"
    for i in range(lines):
        append_runlog(log, **runlog_fields(i))
    write_signed_json(runs / name / "verify.json", verify_doc(passed), doc_type="verify")
    return log
