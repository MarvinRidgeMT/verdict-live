"""Mock evidence pipeline (stand-in for Abhinav's SIE extraction).

    python -m integration.mocks.evidence --incident runs/<run>/incident.json --run-dir runs/<run>

Writes <run-dir>/evidence.json (contracts/evidence.schema.json) and one
run-log line per fact to <run-dir>/runlog.jsonl (component sie.mock, cost 0), exactly as
the real pipeline should. Facts are simple rules on the incident and its logs:
  container.oom_killed   lastState/state.terminated.reason == OOMKilled
  log.first_error_line   first log line containing "error" (case-insensitive)
  alert.firing           one per firing alert
Logs come from <incident dir>/logs/<pod>_<container>[.previous].log when present
(recorded fixtures), else from `kubectl logs` on kind-verdict (read-only).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from integration.mocks.manifests import run_id_for
from verdict_common.cluster import kube_context
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso

COMPONENT = "sie.mock"
KUBECTL_TIMEOUT_S = 30
LOG_LIMIT_BYTES = 2_000_000
MAX_VALUE_CHARS = 300


def _terminated(container: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("last_state", "state"):
        term = (container.get(key) or {}).get("terminated") or {}
        if term.get("reason") == "OOMKilled":
            return term
    return None


def oom_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    facts = []
    for pod in incident["pods"]:
        for c in pod["containers"]:
            term = _terminated(c)
            if term is None:
                continue
            limit = c["resources"]["limits"].get("memory")
            facts.append(
                {
                    "kind": "container.oom_killed",
                    "subject": {
                        "kind": "Pod",
                        "name": pod["name"],
                        "namespace": pod["namespace"],
                        "container": c["name"],
                    },
                    "text": (
                        f"{pod['name']}/{c['name']} terminated with reason OOMKilled "
                        f"(exit {term.get('exitCode')}); {c['restart_count']} restarts; "
                        f"memory limit {limit or 'none'}."
                    ),
                    "value": {
                        "exit_code": term.get("exitCode"),
                        "restart_count": c["restart_count"],
                        "memory_limit": limit,
                    },
                }
            )
    return facts


def alert_facts(incident: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "kind": "alert.firing",
            "subject": {
                "kind": "Alert",
                "name": a["name"],
                "namespace": a["labels"].get("namespace"),
            },
            "text": f"Alert {a['name']} ({a['severity']}) firing since {a['starts_at']}.",
            "value": {"severity": a["severity"], "starts_at": a["starts_at"]},
        }
        for a in incident["alerts"]
        if a["status"] == "firing"
    ]


def _log_file(logs_dir: Path, ptr: dict[str, Any]) -> Path:
    suffix = ".previous" if ptr["previous"] else ""
    return logs_dir / f"{ptr['pod']}_{ptr['container']}{suffix}.log"


def _kubectl_logs(ptr: dict[str, Any]) -> str | None:
    cmd = [
        "kubectl",
        "--context",
        kube_context(),
        f"--request-timeout={KUBECTL_TIMEOUT_S}s",
        "logs",
        "-n",
        ptr["namespace"],
        ptr["pod"],
        "-c",
        ptr["container"],
        f"--since-time={ptr['since']}",
        f"--limit-bytes={LOG_LIMIT_BYTES}",
    ]
    if ptr["previous"]:
        cmd.append("--previous")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S + 5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[sie.mock] kubectl logs failed for {ptr['pod']}: {exc}", file=sys.stderr)
        return None
    if proc.returncode != 0:
        print(f"[sie.mock] kubectl logs {ptr['pod']}: {proc.stderr.strip()}", file=sys.stderr)
        return None
    return proc.stdout


def read_log(ptr: dict[str, Any], logs_dir: Path, mode: str) -> str | None:
    path = _log_file(logs_dir, ptr)
    if mode in ("files", "auto") and path.exists():
        return path.read_text(encoding="utf-8", errors="replace")
    if mode in ("kubectl", "auto") and not (mode == "auto" and logs_dir.exists()):
        return _kubectl_logs(ptr)
    return None


def log_facts(incident: dict[str, Any], logs_dir: Path, mode: str) -> list[dict[str, Any]]:
    facts = []
    if mode == "none":
        return facts
    for ptr in incident["log_pointers"]:
        text = read_log(ptr, logs_dir, mode)
        line = next((ln.strip() for ln in (text or "").splitlines() if "error" in ln.lower()), None)
        if line is None:
            continue
        where = f"{ptr['pod']}/{ptr['container']}" + (" (previous)" if ptr["previous"] else "")
        facts.append(
            {
                "kind": "log.first_error_line",
                "subject": {
                    "kind": "Pod",
                    "name": ptr["pod"],
                    "namespace": ptr["namespace"],
                    "container": ptr["container"],
                },
                "text": f"First log line containing 'error' in {where}: {line}"[:500],
                "value": line[:MAX_VALUE_CHARS],
            }
        )
    return facts


def _run_id(run_dir: Path, explicit: str | None) -> str:
    return explicit or run_id_for(run_dir)


def build_evidence(incident_path: Path, run_dir: Path, logs: str, run_id: str | None) -> dict:
    incident = json.loads(incident_path.read_text(encoding="utf-8"))
    rid = _run_id(run_dir, run_id)
    runlog = run_dir / "runlog.jsonl"
    facts = []
    for rule in (oom_facts, alert_facts):
        facts.extend(_logged(rule(incident), incident, rid, runlog))
    facts.extend(
        _logged(log_facts(incident, incident_path.parent / "logs", logs), incident, rid, runlog)
    )
    return {
        "schema_version": "1.0",
        "incident_id": incident["incident_id"],
        "run_id": rid,
        "producer": COMPONENT,
        "created_at": utc_now_iso(),
        "facts": facts,
    }


def _logged(raw: list[dict[str, Any]], incident: dict, run_id: str, runlog: Path) -> list[dict]:
    """Give each fact an evidence_id and write the run-log line that backs it."""
    out = []
    for fact in raw:
        t0 = time.perf_counter()
        evidence_id = new_id("ev")
        append_runlog(
            runlog,
            run_id=run_id,
            incident_id=incident["incident_id"],
            component=COMPONENT,
            tier="0",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0,
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            tool=f"rule.{fact['kind']}",
            args_digest=args_digest({"kind": fact["kind"], "subject": fact["subject"]}),
            ok=True,
            result_summary=fact["text"][:300],
            evidence_id=evidence_id,
        )
        out.append({"evidence_id": evidence_id, **fact})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m integration.mocks.evidence")
    parser.add_argument("--incident", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--logs", choices=["auto", "files", "kubectl", "none"], default="auto")
    args = parser.parse_args(argv)
    args.run_dir.mkdir(parents=True, exist_ok=True)
    evidence = build_evidence(args.incident, args.run_dir, args.logs, args.run_id)
    out = args.run_dir / "evidence.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"[sie.mock] {len(evidence['facts'])} facts -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
