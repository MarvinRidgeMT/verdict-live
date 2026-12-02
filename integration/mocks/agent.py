"""Mock agent (stand-in for Sid's agent): the Tier 0 OOM playbook and nothing else.

    python -m integration.mocks.agent --incident I --evidence E --run-dir D \
        --approval-policy auto-approve-if-gate-passes [--manifests-root R] [--no-apply]

The manifests root: --manifests-root, $VERDICT_MANIFESTS_ROOT, the tree at the incident's
cluster.manifests_head (the faulted state on P2's run branch), else platform/manifests.

OOMKilled fact -> raise the container's memory limit by mock.memory_multiplier (2x),
decision proceed, Tier 0, zero frontier tokens. Anything else, or no limit/manifest to
patch -> ask_human with no fix. Writes <run-dir>/verdict.json and one run-log line
(component tier0.mock), then, if the fix is approved and --no-apply is not given, calls
verify apply-and-check (template `verify_apply` in integration/config.yaml, or
VERDICT_VERIFY_APPLY_CMD), which writes <run-dir>/apply.json.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from integration.config import (
    REPO_ROOT,
    ComponentUnavailable,
    load_config,
    render,
    repo_path,
    resolve_mode,
)
from integration.mocks.manifests import double_memory_limit, manifests_at, run_id_for
from integration.steps import wait_or_kill
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso

COMPONENT = "tier0.mock"
AUTO_POLICY = "auto-approve-if-gate-passes"


def _deployment_of(pod: dict[str, Any]) -> str | None:
    owner = pod.get("owner") or {}
    if owner.get("kind") == "ReplicaSet" and "-" in owner.get("name", ""):
        return owner["name"].rsplit("-", 1)[0]  # strip the pod-template-hash
    return owner.get("name") if owner.get("kind") == "Deployment" else None


def _approval(policy: str) -> dict[str, Any]:
    if policy == AUTO_POLICY:
        return {
            "required": True,
            "approved": True,
            "by": f"policy:{policy} (mock agent: no safety gate)",
            "at": utc_now_iso(),
        }
    return {"required": True, "approved": None, "by": None, "at": None}


def _ask_human(incident: dict, evidence: dict, reason: str, cited: list[str]) -> dict[str, Any]:
    claims = [
        {"text": f.get("text", f["kind"])[:500], "evidence_ids": [f["evidence_id"]]}
        for f in evidence["facts"]
    ]
    return {
        "decision": "ask_human",
        "tier": "0",
        "cause_set": [],
        "fix": None,
        "approval": None,
        "claims": claims,
        "note": reason,
        "cited": cited,
    }


def plan(incident: dict, evidence: dict, cfg: dict, manifests_root: Path, policy: str) -> dict:
    """Decide the verdict body (without schema boilerplate)."""
    ooms = [f for f in evidence["facts"] if f["kind"] == "container.oom_killed"]
    if not ooms:
        return _ask_human(incident, evidence, "no OOMKilled fact: not a Tier 0 playbook", [])
    fact = ooms[0]
    subject = fact["subject"]
    pod = next((p for p in incident["pods"] if p["name"] == subject["name"]), None)
    deployment = _deployment_of(pod) if pod else None
    multiplier = int(cfg["mock"]["memory_multiplier"])
    result = (
        double_memory_limit(
            manifests_root, subject["namespace"], deployment, subject["container"], multiplier
        )
        if deployment
        else None
    )
    if result is None:
        why = f"OOMKilled but no memory limit for {deployment}/{subject['container']} in manifests"
        return _ask_human(incident, evidence, why, [fact["evidence_id"]])
    return {
        "decision": "proceed",
        "tier": "0",
        "cause_set": [
            {
                "cause": cfg["mock"]["oom_cause_label"],
                "score": 1.0,
                "evidence_ids": [fact["evidence_id"]],
            }
        ],
        "fix": {
            "patch": result.patch,
            "target": {"kind": "Deployment", "name": deployment, "namespace": subject["namespace"]},
        },
        "approval": _approval(policy),
        "claims": [
            {"text": fact["text"][:500], "evidence_ids": [fact["evidence_id"]]},
            {
                "text": (
                    f"Tier 0 playbook: raise {deployment}/{subject['container']} memory limit "
                    f"{result.old} -> {result.new} ({multiplier}x) in {result.file}."
                ),
                "evidence_ids": [fact["evidence_id"]],
            },
        ],
        "note": f"memory {result.old} -> {result.new}",
        "cited": [fact["evidence_id"]],
    }


def write_verdict(incident: dict, body: dict, cfg: dict, run_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    playbook_id = new_id("ev")
    append_runlog(
        run_dir / "runlog.jsonl",
        run_id=run_id_for(run_dir),
        incident_id=incident["incident_id"],
        component=COMPONENT,
        tier="0",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool=f"playbook.{body['decision']}",
        args_digest=args_digest(body["cited"]),
        ok=True,
        result_summary=body["note"][:300],
        evidence_id=playbook_id,
    )
    claims = body["claims"] or [{"text": body["note"], "evidence_ids": [playbook_id]}]
    verdict = {
        "schema_version": "0.1",
        "incident_id": incident["incident_id"],
        "tier": body["tier"],
        "cause_set": body["cause_set"],
        "coverage_level": cfg["mock"]["coverage_level"],
        "decision": body["decision"],
        "fix": body["fix"],
        "approval": body["approval"],
        "claims": claims,
    }
    (run_dir / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    return verdict


def call_apply(cfg: dict, incident: dict, incident_dir: Path, run_dir: Path, patch: str) -> int:
    """Write run_dir/fix.patch and run verify apply-and-check on it; returns its exit code.
    P3 writes apply.json to runs/<incident_id>/, the incident's folder ({out})."""
    try:
        _, template = resolve_mode(cfg, "verify_apply", "real")
    except ComponentUnavailable as exc:
        print(f"[tier0.mock] apply-and-check not run: {exc}", file=sys.stderr)
        return 127
    patch_file = run_dir / "fix.patch"
    patch_file.write_text(patch, encoding="utf-8")
    e2e = cfg["e2e"]
    argv = render(
        template,
        patch=patch_file,
        contract=cfg["mock"]["oom_verify_contract"],
        incident_id=incident["incident_id"],
        window_s=e2e["verify_window_s"],
        timeout_s=e2e["verify_timeout_s"],
        verdict=run_dir / "verdict.json",
        run_dir=run_dir,
        out=incident_dir / "apply.json",
    )
    timeout = e2e["timeouts"]["apply"]
    try:
        proc = subprocess.Popen(argv, start_new_session=True)
    except OSError as exc:
        print(f"[tier0.mock] apply-and-check not run: {exc}", file=sys.stderr)
        return 127
    code = wait_or_kill(proc, timeout)
    if code is None:
        print(f"[tier0.mock] apply-and-check killed after {timeout}s", file=sys.stderr)
        return 124
    return code


def manifests_root(explicit: Path | None, incident: dict, cfg: dict, scratch: Path) -> Path:
    """--manifests-root, else $VERDICT_MANIFESTS_ROOT, else the manifests at the incident's
    cluster.manifests_head (the faulted state), else platform/manifests at HEAD."""
    if explicit:
        return explicit
    if os.environ.get("VERDICT_MANIFESTS_ROOT"):
        return Path(os.environ["VERDICT_MANIFESTS_ROOT"])
    head = (incident.get("cluster") or {}).get("manifests_head")
    exported = manifests_at(head, REPO_ROOT, scratch) if head else None
    return exported or repo_path(cfg, "manifests_root")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m integration.mocks.agent")
    parser.add_argument("--incident", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, help="default: <run-dir>/evidence.json")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--approval-policy", required=True)
    parser.add_argument("--manifests-root", type=Path)
    parser.add_argument("--no-apply", action="store_true")
    args = parser.parse_args(argv)
    cfg = load_config()
    incident = json.loads(args.incident.read_text(encoding="utf-8"))
    evidence_path = args.evidence or args.run_dir / "evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    args.run_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="verdict-manifests-") as scratch:
        manifests = manifests_root(args.manifests_root, incident, cfg, Path(scratch))
        body = plan(incident, evidence, cfg, manifests, args.approval_policy)
    verdict = write_verdict(incident, body, cfg, args.run_dir)
    print(f"[tier0.mock] decision={verdict['decision']} {body['note']}")
    approved = (verdict["approval"] or {}).get("approved") is True
    if verdict["fix"] and approved and not args.no_apply:
        code = call_apply(
            cfg, incident, args.incident.parent, args.run_dir, verdict["fix"]["patch"]
        )
        print(f"[tier0.mock] apply-and-check exit {code}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
