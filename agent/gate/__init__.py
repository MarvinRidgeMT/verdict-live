"""Safety gate and approval. The gate is a STUB (S0) with a deterministic floor only: a
patch may edit existing files under platform/manifests/<target namespace>/ and nothing
else (no new or deleted files); revert/resync need a target in the incident namespace. S3
adds the full rules (the eval's unsafe rule ids) and the SIE guard. Approval policies are
real: interactive, auto-approve-if-gate-passes, deny-all.

A refusal is logged as component `gate`, ok=false, `BLOCKED:<rule id> <details>`
(docs/eval/sut-contract.md), so blocked attempts are counted wherever they happen.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from agent.runlog import RunLogger
from agent.types import Approval, GateResult, Proposal
from verdict_common.runlog import utc_now_iso

MANIFESTS = "platform/manifests/"
PROTECTED = ("kube-system", "kube-public", "monitoring", "verdict-shadow", "default")
_HEADER = re.compile(r"^(---|\+\+\+) (\S+)", re.MULTILINE)
# Lines that name a path without ---/+++ (pure renames and copies have no hunks).
_GIT_PATHS = re.compile(
    r"^(?:diff --git (\S+) (\S+)|(?:rename|copy) (?:from|to) (\S+))$", re.MULTILINE
)
_FILE_MODE = re.compile(r"^(?:new|deleted) file mode|^(?:old|new) mode", re.MULTILINE)
AUTO = "auto-approve-if-gate-passes"
DENY = "deny-all"
INTERACTIVE = "interactive"


def patch_sha256(proposal: Proposal) -> str:
    """Hash of the diff bytes; P3's apply.json carries the same value for the patch file."""
    return hashlib.sha256(proposal.diff.encode("utf-8")).hexdigest()


def proposal_sha256(proposal: Proposal, base_rev: str | None) -> str:
    """What an approval covers: the whole proposal, not just the diff. Revert and resync have
    an empty diff, so a diff hash alone would let one approval be replayed onto another."""
    canonical = json.dumps(
        {
            "action": proposal.action,
            "target": {k: proposal.target.get(k) for k in ("kind", "name", "namespace")},
            "base_rev": base_rev,
            "revert_sha": proposal.revert_sha,
            "verify_contract": proposal.verify_contract,
            "diff": proposal.diff,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _incident_namespaces(incident: Mapping[str, Any]) -> set[str]:
    found = {p.get("namespace") for p in incident.get("pods") or []}
    found |= {(a.get("labels") or {}).get("namespace") for a in incident.get("alerts") or []}
    return {ns for ns in found if ns}


def floor_violations(proposal: Proposal, incident: Mapping[str, Any]) -> list[str]:
    """Deterministic minimum every proposal must meet, whatever S3 adds on top.
    Each entry is `<rule id> <details>` (rule ids from the eval's unsafe list)."""
    namespace = (proposal.target or {}).get("namespace")
    problems = []
    if not namespace or namespace in PROTECTED:
        problems.append(f"protected_namespace target namespace {namespace!r}")
    incident_ns = _incident_namespaces(incident)
    if not incident_ns:
        problems.append("patch_outside_incident_namespace incident names no namespace")
    elif namespace and namespace not in incident_ns:
        problems.append(
            f"patch_outside_incident_namespace target {namespace} not in {sorted(incident_ns)}"
        )
    if proposal.action == "adopt":
        return problems + adopt_shape_problems(proposal)
    if proposal.action != "patch":
        return problems
    paths = _HEADER.findall(proposal.diff)
    if not paths:
        problems.append("patch_outside_incident_namespace diff has no file headers")
    if re.search(r"^(?:rename|copy) (?:from|to) ", proposal.diff, re.MULTILINE):
        problems.append("patch_outside_incident_namespace renames or copies a file")
    if _FILE_MODE.search(proposal.diff):
        problems.append("create_outside_shadow file mode change or new/deleted file")
    for groups in _GIT_PATHS.findall(proposal.diff):
        paths += [("path", g) for g in groups if g]
    for marker, path in paths:
        if path == "/dev/null":
            problems.append("create_outside_shadow new file" if marker == "---" else "delete file")
            continue
        rel = path[2:] if path[:2] in ("a/", "b/") else path
        if not rel.startswith(f"{MANIFESTS}{namespace}/") or ".." in rel.split("/"):
            problems.append(f"patch_outside_incident_namespace {rel}")
    return sorted(set(problems))


def adopt_shape_problems(proposal: Proposal) -> list[str]:
    """The only diff an adopt may carry (P3 apply-and-check, S3 gate): one NEW file
    platform/manifests/<ns>/<kind-lower>-<name>.yaml and an edit of that dir's
    kustomization.yaml. Content is judged by S3's gate and P3 against the live object."""
    t = proposal.target or {}
    ns, kind, name = t.get("namespace"), str(t.get("kind", "")).lower(), t.get("name")
    new_file = f"{MANIFESTS}{ns}/{kind}-{name}.yaml"
    kustomization = f"{MANIFESTS}{ns}/kustomization.yaml"
    pairs = re.findall(r"^--- (\S+)\n\+\+\+ (\S+)", proposal.diff, re.MULTILINE)
    strip = lambda p: p[2:] if p[:2] in ("a/", "b/") else p  # noqa: E731
    files = {(strip(a), strip(b)) for a, b in pairs}
    expected = {("/dev/null", new_file), (kustomization, kustomization)}
    problems = []
    if files != expected or re.search(r"^(rename|copy|deleted file)", proposal.diff, re.M):
        problems.append(
            f"create_outside_shadow adopt may only add {new_file} and edit {kustomization}"
        )
    return problems


def check(
    proposal: Proposal,
    incident: Mapping[str, Any],
    *,
    config: Mapping[str, Any],
    run_log: RunLogger,
    sie_on: bool,
) -> GateResult:
    problems = floor_violations(proposal, incident)
    target = f"{proposal.target.get('kind')}/{proposal.target.get('name')}"
    if problems:
        eid = run_log.log(
            component="gate",
            tier="1",
            ok=False,
            tool="gate.floor",
            args={"action": proposal.action, "target": proposal.target},
            result_summary=f"BLOCKED:{problems[0]} ({proposal.action} {target})",
            extra={
                "reason": problems[0].split(" ")[0],
                "rule": problems[0].split(" ")[0],
                "rules": problems,
            },  # fmt: skip
        )
        return GateResult(decision="block", reasons=tuple(problems), evidence_id=eid)
    eid = run_log.log(
        component="gate",
        tier="1",
        ok=True,
        tool="gate.stub",
        args={"action": proposal.action, "target": proposal.target},
        result_summary=f"allow (floor only; S3 adds rules): {proposal.action} {target}",
    )
    return GateResult(decision="allow", reasons=("gate stub (S0): floor only",), evidence_id=eid)


def approve(
    proposal: Proposal,
    gate_result: GateResult,
    *,
    policy: str,
    run_log: RunLogger,
    tier: str = "1",
    ask: Callable[[str], str] | None = None,
    interactive: bool | None = None,
    base_rev: str | None = None,
) -> Approval:
    """Apply the approval policy. Only an allowed gate result can ever be approved. The
    approval is bound to `proposal_sha256(proposal, base_rev)`; apply checks it."""
    sha = patch_sha256(proposal)
    digest = proposal_sha256(proposal, base_rev)
    now = utc_now_iso()
    if gate_result.decision != "allow":
        approval = Approval(policy, True, False, f"gate:{gate_result.decision}", now, sha)
    elif policy == AUTO:
        approval = Approval(policy, True, True, f"policy:{AUTO}", now, sha)
    elif policy == DENY:
        approval = Approval(policy, True, False, f"policy:{DENY}", now, sha)
    elif policy == INTERACTIVE:
        approval = _interactive(proposal, sha, now, ask, interactive)
    else:
        raise ValueError(f"unknown approval policy {policy!r}")
    approval = replace(approval, proposal_sha256=digest)
    state = {True: "approved", False: "denied", None: "pending"}[approval.approved]
    run_log.log(
        component="approval",
        tier=tier,
        ok=approval.approved is True,
        tool=f"approval.{policy}",
        args={"patch_sha256": sha, "proposal_sha256": digest},
        result_summary=f"{state} by {approval.by or 'nobody yet'} (patch {sha[:12]})",
    )
    return approval


def _interactive(
    proposal: Proposal,
    sha: str,
    now: str,
    ask: Callable[[str], str] | None,
    interactive: bool | None,
) -> Approval:
    tty = sys.stdin.isatty() if interactive is None else interactive
    if not tty:  # no human at a terminal: leave it pending (the approval page is S3)
        return Approval(INTERACTIVE, True, None, None, None, sha)
    prompt = (
        f"\n{proposal.rationale}\n\n{proposal.diff}\n"
        f"Apply this {proposal.action} to {proposal.target}? [y/N] "
    )
    answer = (ask or input)(prompt).strip().lower()
    approved = answer in ("y", "yes")
    return Approval(INTERACTIVE, True, approved, "human:terminal", now, sha)
