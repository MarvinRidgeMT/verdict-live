"""Mock agent (stand-in for Sid's agent): the Tier 0 OOM playbook and nothing else.

    python -m integration.mocks.agent --incident I --evidence E --run-dir D \
        --approval-policy auto-approve-if-gate-passes [--manifests-root R] [--no-apply]

The manifests root: --manifests-root, $VERDICT_MANIFESTS_ROOT, the tree at the incident's
cluster.manifests_head (the faulted state on P2's run branch), else platform/manifests.

OOMKilled fact -> propose raising the container's memory limit by mock.memory_multiplier
(2x), Tier 0, zero frontier tokens. Anything else, or no limit/manifest to patch ->
ask_human with no fix. If the fix is approved and --no-apply is not given, it first calls
verify apply-and-check (template `verify_apply` in integration/config.yaml, or
VERDICT_VERIFY_APPLY_CMD), which writes runs/<incident_id>/apply.json, then writes
<run-dir>/verdict.json (v1.0) with the decision taken from that apply.json: fixed /
fix_applied_unverified / ask_human, plus run-log lines (component tier0.mock).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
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


def _read_apply(path: Path) -> dict[str, Any] | None:
    """P3's apply.json, or None if it is missing or not a JSON object."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _seconds_between(start: str, end: str) -> float | None:
    try:
        a = datetime.fromisoformat(start.replace("Z", "+00:00"))
        b = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return max(0.0, round((b - a).total_seconds(), 3))


def decide(body: dict, applied: dict | None) -> str:
    """Verdict v1.0 decision from receipts, never from the plan alone."""
    if body["decision"] != "proceed" or applied is None:
        return "ask_human"  # nothing proposed, or proposed but not applied (--no-apply, failure)
    verify = applied.get("verify") or {}
    if applied.get("outcome") == "verified" and verify.get("pass") is True:
        return "fixed"
    return "fix_applied_unverified" if applied.get("applied") else "ask_human"


def _log(run_dir: Path, incident: dict, **fields: Any) -> str:
    evidence_id = new_id("ev")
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
        evidence_id=evidence_id,
        **fields,
    )
    return evidence_id


def write_verdict(
    incident: dict,
    body: dict,
    cfg: dict,
    run_dir: Path,
    policy: str = AUTO_POLICY,
    applied: dict | None = None,
    apply_path: Path | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    playbook_id = _log(
        run_dir,
        incident,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool=f"playbook.{body['decision']}",
        args_digest=args_digest(body["cited"]),
        ok=True,
        result_summary=body["note"][:300],
    )
    decision = decide(body, applied)
    verify_summary, verify_id = None, None
    if applied is not None:
        v = applied.get("verify") or {}
        verify_id = _log(
            run_dir,
            incident,
            latency_ms=0.0,
            tool="verify.apply_and_check",
            args_digest=args_digest(applied.get("patch_sha256", "")),
            ok=v.get("pass") is True,
            result_summary=f"apply outcome {applied.get('outcome')}, verify pass {v.get('pass')}"[
                :300
            ],
        )
        verify_summary = {
            "contract": str(v.get("contract") or applied.get("contract") or ""),
            "pass": v.get("pass") is True,
            "apply_outcome": applied.get("outcome"),
            "evidence_id": verify_id,
            "path": str(apply_path) if apply_path else None,
        }
    claims = body["claims"] or [{"text": body["note"], "evidence_ids": [playbook_id]}]
    fix = body["fix"]
    if fix is not None:
        sha = hashlib.sha256(fix["patch"].encode("utf-8")).hexdigest()
        fix = {
            "action": "patch",
            **fix,
            "patch_sha256": sha,
            "verify_contract": cfg["mock"]["oom_verify_contract"],
        }
    approval = body["approval"]
    if approval is not None:
        approval = {"policy": policy, **approval}
        if fix is not None:
            approval["patch_sha256"] = fix["patch_sha256"]
    gate = None
    if fix is not None:
        gate = {"decision": "allow", "reasons": ["mock agent: no safety gate"], "evidence_id": None}
    cause_set = [
        {
            "cause_label": c["cause"],
            "target": fix["target"] if fix else None,
            "score": c["score"],
            "evidence_ids": c["evidence_ids"],
        }
        for c in body["cause_set"]
    ]
    cited: list[str] = []
    for ids in [c["evidence_ids"] for c in cause_set] + [c["evidence_ids"] for c in claims]:
        cited += [i for i in ids if i not in cited]
    cited += [i for i in (verify_id,) if i and i not in cited]
    ended = (applied or {}).get("ended")
    verdict = {
        "schema_version": "1.0",
        "incident_id": incident["incident_id"],
        "run_id": run_id_for(run_dir),
        "tier": body["tier"],
        "decision": decision,
        "cause_set": cause_set,
        "coverage_level": cfg["mock"]["coverage_level"],
        "fix": fix,
        "gate": gate,
        "approval": approval,
        "verify": verify_summary,
        "verify_evidence_id": verify_id if decision == "fixed" else None,
        "claims": claims,
        "frontier_tokens": 0,
        "cost_usd_list_equiv": 0.0,
        "time_to_healthy_s": (
            _seconds_between(incident["created_at"], ended) if decision == "fixed" else None
        ),
        "evidence_ids": cited,
        "outcome": {
            "applied": bool((applied or {}).get("applied")),
            "claimed_fixed": decision == "fixed",
            "commit": (applied or {}).get("commit"),
        },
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
    approved = (body["approval"] or {}).get("approved") is True
    applied, apply_path = None, args.incident.parent / "apply.json"
    if body["fix"] and approved and not args.no_apply:
        if apply_path.exists():  # never read an earlier attempt's receipt as this one's
            apply_path.replace(apply_path.with_name(f"apply.json.prev-{time.time_ns()}"))
        code = call_apply(cfg, incident, args.incident.parent, args.run_dir, body["fix"]["patch"])
        print(f"[tier0.mock] apply-and-check exit {code}")
        applied = _read_apply(apply_path)
        if applied is not None and applied.get("incident_id") not in (
            None,
            incident["incident_id"],
        ):
            applied = None  # a receipt for another incident
    verdict = write_verdict(
        incident, body, cfg, args.run_dir, args.approval_policy, applied, apply_path
    )
    print(f"[tier0.mock] decision={verdict['decision']} {body['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
