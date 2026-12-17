"""Tier 0 replay of a learned approval (opt-in; docs/demo/learn-from-approval.md).

route() hands Tier 0 a RouteDecision whose `learned` is a fix that a person approved and
verify confirmed on a past incident with the same signature. This builds the same Proposal
again, but only if it still fits the cluster's manifests at the incident's manifests_head:

- patch: touches exactly the target's manifest file and applies cleanly there (git apply
  --check on a scratch copy);
- resync: the target's manifest exists at that revision;
- revert: the commit to revert is one of this incident's recent commits.

Anything else steps down to Tier 1. No model is called. The proposal then goes through the
same gate, approval policy, apply-and-check, verify and revert as every other fix.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent.runlog import RunLogger
from agent.tier0.manifests import ManifestError, find_doc, read_file, resolve_commit
from agent.types import Proposal, RouteDecision, Tier0Result

COMPONENT = "tier0"


class _StepDown(Exception):
    pass


def _patch_paths(diff: str) -> tuple[str, ...]:
    try:
        from verify.shadow.patchfile import PatchRejected, parse_patch  # noqa: PLC0415
    except ImportError:  # verify not installed: read the +++ headers ourselves
        paths = []
        for line in diff.splitlines():
            if line.startswith("+++ "):
                raw = line[4:].split("\t")[0].strip()
                paths.append(raw[2:] if raw.startswith("b/") else raw)
        return tuple(paths)
    try:
        return tuple(parse_patch(diff).paths)
    except PatchRejected as exc:
        raise _StepDown(f"learned_patch_rejected:{exc.reason}") from exc


def _applies(repo_root: Path, rev: str, path: str, diff: str) -> bool:
    """Does `diff` apply cleanly to `path` as it is at `rev`? Checked on a scratch copy."""
    try:
        text = read_file(repo_root, path, rev)
    except ManifestError:
        return False
    with tempfile.TemporaryDirectory(prefix="verdict-learned-") as tmp:
        dest = Path(tmp) / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        done = subprocess.run(
            ["git", "apply", "--check", "-"],
            input=diff,
            cwd=tmp,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    return done.returncode == 0


def _check(fix: Any, incident: Mapping[str, Any], repo_root: Path) -> None:
    rev = resolve_commit(repo_root, (incident.get("cluster") or {}).get("manifests_head"))
    if rev is None:
        raise _StepDown("manifests_head_unknown")
    t = fix.target
    doc = find_doc(repo_root, t["kind"], t["name"], rev=rev)
    if doc is None:
        raise _StepDown("manifest_not_found")
    if fix.action == "patch":
        if _patch_paths(fix.patch) != (doc.path,):
            raise _StepDown("learned_patch_outside_target")
        if not _applies(repo_root, rev, doc.path, fix.patch):
            raise _StepDown("learned_patch_does_not_apply")
    elif fix.action == "revert":
        shas = [str(c.get("sha", "")) for c in incident.get("recent_commits", [])]
        sha = fix.revert_sha or ""
        if len(sha) < 7 or not any(s.startswith(sha) or sha.startswith(s) for s in shas if s):
            raise _StepDown("learned_revert_not_in_incident")
    elif fix.action != "resync":
        raise _StepDown(f"learned_action_not_replayable:{fix.action}")


def replay(
    decision: RouteDecision,
    incident: Mapping[str, Any],
    *,
    run_log: RunLogger,
    repo_root: Path,
) -> Tier0Result:
    fix = decision.learned
    base = {"learned_from": fix.incident_id, "action": fix.action, "route_source": "learned"}
    try:
        _check(fix, incident, Path(repo_root))
    except Exception as exc:  # noqa: BLE001 - any failure here means Tier 1, never a crash
        reason = str(exc) if isinstance(exc, _StepDown) else f"internal_error:{type(exc).__name__}"
        ev = run_log.log(
            component=COMPONENT,
            tier="0",
            ok=True,
            result_summary=f"step down: {reason}"[:300],
            args={"learned_from": fix.incident_id, "target": fix.target},
            extra={**base, "step_down": reason},
        )
        ids = (*decision.evidence_ids, ev)
        return Tier0Result(status="step_down", step_down_reason=reason, evidence_ids=ids)
    t = fix.target
    ev = run_log.log(
        component=COMPONENT,
        tier="0",
        ok=True,
        result_summary=f"proposal: {fix.action} {t['kind']}/{t['name']} "
        f"(learned from {fix.incident_id})",
        args={"learned_from": fix.incident_id, "target": t},
        extra={**base, "verify_contract": fix.verify_contract},
    )
    ids = (*decision.evidence_ids, ev)
    proposal = Proposal(
        diff=fix.patch if fix.action == "patch" else "",
        rationale=(
            f"learned_approval: incident {fix.incident_id} had the same symptoms "
            f"({fix.signature}); a person approved this {fix.action} of {t['kind']}/{t['name']} "
            f"and independent verify confirmed it. Replaying the same fix [{ev}]."
        ),
        evidence_ids=ids,
        cause_label=fix.cause_label,
        target=dict(t),
        verify_contract=fix.verify_contract,
        revert_sha=fix.revert_sha if fix.action == "revert" else None,
        action=fix.action,
    )
    return Tier0Result(status="proposal", proposal=proposal, evidence_ids=ids)
