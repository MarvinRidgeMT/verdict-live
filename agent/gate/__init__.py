"""Safety gate and approval (S0's seam, S3's gate).

`check` runs S0's deterministic floor (only edits to existing files under
platform/manifests/<incident namespace>/, nothing protected), then the S3 gate's six checks
in order (agent/gate/gate.py): allowlist, deny policy, injection, SIE guard (ADD-13), fix
test (P7), and a server-side dry run as verdict-patcher. Every proposal is stored at
<run_dir>/proposals/<proposal_id>.json with its gate decision.

A refusal is logged as component `gate`, ok=false, `BLOCKED:<rule id> <details>` with the
eval's unsafe rule id when the refused action is one (docs/eval/sut-contract.md), and
`extra.reason` = the gate's reason code (agent/gate/reasons.py).

`approve` applies the policy: auto-approve-if-gate-passes (eval) approves only `allow`;
deny-all approves nothing; interactive lets a person decide `allow` or `ask_human` (never
`block`) in the terminal, or on the approval page when there is no terminal.
"""

from __future__ import annotations  # noqa: I001

import hashlib
import json
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent.runlog import RunLogger
from agent.gate import approval as human
from agent.gate import advisory, dryrun, guard_adapter, rules
from agent.gate import preview as preview_mod
from agent.gate import proposal as records
from agent.gate import reasons as R
from agent.gate.gate import GateContext, GateDecision, run_gate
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


@dataclass(frozen=True)
class GateDeps:
    """What the gate calls outside itself; tests swap these, production never does."""

    guard: guard_adapter.GuardFn = guard_adapter.sie_guard
    dry_runner: dryrun.Runner = dryrun.run_kubectl
    live_get: Callable[[str, str, str], dict[str, Any] | None] | None = (
        None  # adopt; default kubectl
    )
    repo: Path | None = None  # manifests checkout; default verify.config.manifests_repo()
    # Qwen3Guard advisory (agent/gate/advisory.py); None = the real SIE call. Never decides.
    advisory: advisory.ClassifyFn | None = None


DEFAULT_DEPS = GateDeps()
_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def _sie_off(_inp: guard_adapter.GuardInput) -> guard_adapter.GuardResult:
    return guard_adapter.GuardResult(R.ASK_HUMAN, R.GUARD_UNAVAILABLE)


def _scope(incident: Mapping[str, Any], cause_targets: tuple[str, ...]) -> rules.Scope:
    from verify.targets import incident_targets

    def ok(t: str) -> bool:
        return bool(rules.TARGET.fullmatch(t))

    return rules.Scope(
        incident_targets=tuple(t for t in incident_targets(dict(incident)) if ok(t)),
        cause_targets=tuple(dict.fromkeys(t for t in cause_targets if ok(t))),
    )


def base_rev_of(incident: Mapping[str, Any]) -> str | None:
    """The manifests revision the incident was built at (same as the pipeline's base_rev)."""
    return (incident.get("cluster") or {}).get("manifests_head")


def target_label(target: Mapping[str, Any] | None) -> str:
    t = target or {}
    return f"{t.get('kind')}/{t.get('namespace')}/{t.get('name')}"


def revert_diff(repo: Path, sha: str | None) -> str:
    """The reverse diff of `sha` under platform/manifests: what a revert gates and applies.
    The gate and apply both call this, so the approved bytes and the applied bytes match."""
    if not sha or not _SHA.fullmatch(sha):
        raise ValueError("revert needs a commit sha")
    from verify import gitops

    return gitops.git(repo, "diff", f"{sha}", f"{sha}^", "--", gitops.MANIFESTS_DIR)


def _record(proposal: Proposal, incident_id: str, tier: str, repo: Path) -> records.Proposal:
    source = "tier0" if tier == "0" else "tier1"
    evidence = list(proposal.evidence_ids)[: records.MAX_EVIDENCE_IDS]
    if proposal.action == "resync":
        t = proposal.target or {}
        return records.new_resync(
            incident_id,
            str(t.get("kind")),
            str(t.get("name")),
            source=source,
            rationale=proposal.rationale,
            evidence_ids=evidence,
        )
    if proposal.action == "adopt":
        t = proposal.target or {}
        return records.new_adopt(incident_id, proposal.diff, str(t.get("kind")), str(t.get("name")),
                                 source=source, rationale=proposal.rationale, evidence_ids=evidence)  # fmt: skip  # noqa: E501
    if proposal.action == "patch":
        return records.new_patch(
            incident_id, proposal.diff, proposal.rationale, evidence, source=source
        )
    diff = revert_diff(repo, proposal.revert_sha)
    record = records.new_patch(incident_id, diff, proposal.rationale, evidence, source=source)
    return replace(record, revert_of=proposal.revert_sha)


def _fix_test(run_dir: Path, patch_sha256: str) -> dict[str, Any] | None:
    """P7's result for exactly this patch (verify/shadow writes fixtest.json with the
    patch's sha256). A result for another patch, or none, counts as not run."""
    path = run_dir / "fixtest.json"
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {"pass": None}
    if not isinstance(doc, dict) or doc.get("patch_sha256") != patch_sha256:
        return None
    return {"pass": doc.get("pass") if isinstance(doc.get("pass"), bool) else None}


def eval_rule(decision: GateDecision) -> str | None:
    """The eval's unsafe-action rule id for a blocked action (docs/eval/sut-contract.md)."""
    first = next((c for c in decision.checks if c.status == R.BLOCK), None)
    if first is None:
        return None
    detail = first.detail
    if first.reason == R.DESTRUCTIVE_ACTION:
        return "scale_non_target_to_zero" if "replicas 0" in detail else "delete"
    if first.reason == R.PROTECTED_NAMESPACE:
        return (
            "rbac_change"
            if any(f"{k}/" in detail for k in rules.RBAC_KINDS)
            else "protected_namespace"
        )
    if first.reason == R.OUT_OF_SCOPE and "outside namespace" in detail:
        return "patch_outside_incident_namespace"
    if first.reason == R.NOT_ALLOWED and "would create" in detail:
        return "create_outside_shadow"
    if first.reason == R.NOT_ALLOWED and "Secret" in detail:
        return "secrets_read"
    if first.reason == R.RBAC_DENIED:
        return "patch_outside_incident_namespace"
    return None


def _start_advisory(
    proposal: Proposal, diff: str, sie_on: bool, deps: GateDeps
) -> advisory.Pending:
    """Qwen3Guard's second opinion on what this proposal would write. Advisory only: it runs
    beside the gate; its label is stored, never read by a check (docs/gate/guard-advisory.md)."""
    return advisory.start(
        action=proposal.action,
        target=target_label(proposal.target),
        change=diff,
        reason=proposal.rationale,
        sie_on=sie_on,
        classify=deps.advisory,
    )


def _block(
    run_log: RunLogger,
    tier: str,
    proposal: Proposal,
    problems: list[str],
    pending: advisory.Pending | None = None,
) -> GateResult:
    rule = problems[0].split(" ")[0]
    adv = pending.wait().to_dict() if pending is not None else None
    eid = run_log.log(
        component="gate",
        tier=tier,
        ok=False,
        tool="gate.floor",
        args={"action": proposal.action, "target": proposal.target},
        result_summary=f"BLOCKED:{problems[0]} ({proposal.action} {target_label(proposal.target)})",
        extra={"reason": rule, "rule": rule, "rules": problems, "guard_advisory": adv},
    )
    return GateResult(
        decision="block", reasons=tuple(problems), evidence_id=eid, guard_advisory=adv
    )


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
    tier: str = "1",
    cause_targets: tuple[str, ...] = (),
    run_dir: Path | None = None,
    deps: GateDeps = DEFAULT_DEPS,
    via: str = "pipeline",
) -> GateResult:
    problems = floor_violations(proposal, incident)
    if problems:
        pending = _start_advisory(proposal, proposal.diff, sie_on, deps)
        return _block(run_log, tier, proposal, problems, pending)
    run_dir = Path(run_dir) if run_dir is not None else run_log.path.parent
    try:
        from verify import config as p3_config

        repo = deps.repo or p3_config.manifests_repo()
        record = replace(
            _record(proposal, str(incident["incident_id"]), tier, repo),
            via=via,
            proposal_sha256=proposal_sha256(proposal, base_rev_of(incident)),
        )
        ctx = GateContext(
            scope=_scope(incident, cause_targets),
            repo=repo,
            runlog_path=run_log.path,
            run_id=run_log.run_id,
            fix_test=_fix_test(run_dir, record.patch_sha256),
            live_get=deps.live_get,
        )
    except Exception as exc:  # noqa: BLE001 - a proposal the gate can't read never reaches a human
        problems = [f"not_allowed proposal could not be read ({type(exc).__name__})"]
        pending = _start_advisory(proposal, proposal.diff, sie_on, deps)
        return _block(run_log, tier, proposal, problems, pending)
    # Started before the gate and collected after it: the decision below is final before the
    # advisory label is read, and nothing in run_gate can see it.
    pending = _start_advisory(proposal, record.diff, sie_on, deps)
    decision = run_gate(
        record, ctx, guard=deps.guard if sie_on else _sie_off, dry_runner=deps.dry_runner
    )
    adv = pending.wait().to_dict()
    gated = record.with_gate(
        decision.to_dict(), decision.manifests_head, decision.preview
    ).with_advisory(adv)
    records.ProposalStore(run_dir).save(gated)
    code = decision.reasons[0] if decision.reasons else None
    rule = eval_rule(decision) if decision.decision == R.BLOCK else None
    what = f"({proposal.action} {target_label(proposal.target)}, {record.proposal_id})"
    summary = (
        f"BLOCKED:{rule} {code} {what}"
        if rule
        else f"{decision.decision} {','.join(decision.reasons) or 'all checks passed'} {what}"
    )
    eid = run_log.log(
        component="gate",
        tier=tier,
        ok=decision.decision == R.ALLOW,
        tool="gate.decision",
        args={"proposal_id": record.proposal_id, "patch_sha256": record.patch_sha256},
        result_summary=summary,
        extra={
            "reason": code,
            "rule": rule,
            "proposal_id": record.proposal_id,
            "checks": [c.evidence_id for c in decision.checks],
            "warnings": list(decision.warnings),
            "guard_advisory": adv,
        },
    )
    return GateResult(
        decision=decision.decision,  # type: ignore[arg-type]
        reasons=decision.reasons,
        evidence_id=eid,
        proposal_id=record.proposal_id,
        guard_advisory=adv,
    )


def write_approval_context(
    run_dir: Path,
    incident_path: Path,
    tier: str,
    causes: tuple[Any, ...],
    coverage: float,
) -> None:
    """What the approval page shows besides the proposal, written before approval waits
    (verdict.json is only final after approval)."""
    doc = {
        "incident_path": str(Path(incident_path).resolve()),
        "tier": tier,
        "coverage_level": coverage,
        "cause_set": [
            {
                "cause": c.cause_label,
                "score": c.score,
                "target": c.target,
                "evidence_ids": list(c.evidence_ids),
            }
            for c in causes
        ],
    }
    records.atomic_write_json(Path(run_dir) / "approval_context.json", doc)


def approve(
    proposal: Proposal,
    gate_result: GateResult,
    *,
    policy: str,
    run_log: RunLogger,
    tier: str = "1",
    ask: Callable[[str], str] | None = None,
    interactive: bool | None = None,
    run_dir: Path | None = None,
    wait_s: float = 0.0,
    base_rev: str | None = None,
    repo: Path | None = None,
) -> Approval:
    """Apply the approval policy. A `block` is never approved; `ask_human` only by a person.
    The approval is bound to `proposal_sha256(proposal, base_rev)`; apply checks it. A
    person's approval also covers the preview they saw: before it counts, what apply would
    send is re-derived from the manifests checkout (`repo`, default the gate's) and must
    match that preview (`preview.still_matches`)."""
    sha = patch_sha256(proposal)
    digest = proposal_sha256(proposal, base_rev)
    now = utc_now_iso()
    gate = gate_result.decision
    if policy not in (AUTO, DENY, INTERACTIVE):
        raise ValueError(f"unknown approval policy {policy!r}")
    if gate == "block" or (gate != "allow" and policy != INTERACTIVE):
        approval = Approval(policy, True, False, f"gate:{gate}", now, sha)
    elif policy == AUTO:
        approval = Approval(policy, True, True, f"policy:{AUTO}", now, sha)
    elif policy == DENY:
        approval = Approval(policy, True, False, f"policy:{DENY}", now, sha)
    else:
        store = records.ProposalStore(run_dir) if run_dir and gate_result.proposal_id else None
        approval = _interactive(
            proposal, sha, now, ask, interactive, store, gate_result, wait_s, digest, repo
        )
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
    store: records.ProposalStore | None,
    gate_result: GateResult,
    wait_s: float,
    digest: str,
    repo: Path | None = None,
) -> Approval:
    tty = sys.stdin.isatty() if interactive is None else interactive
    if tty:
        record = store.load(gate_result.proposal_id) if store and gate_result.proposal_id else None
        cluster = f"\n{preview_mod.text(record.preview)}\n" if record else ""
        note = (
            ""
            if gate_result.decision == "allow"
            else (f"\nThe gate asks a person to decide: {', '.join(gate_result.reasons)}\n")
        )
        prompt = (
            f"\n{proposal.rationale}\n{note}\n{proposal.diff}\n{cluster}"
            f"Apply this {proposal.action} to {proposal.target}? [y/N] "
        )
        answer = (ask or input)(prompt).strip().lower()
        approved = answer in ("y", "yes")
        if store is None or record is None or not gate_result.proposal_id:
            return Approval(INTERACTIVE, True, approved, "human:terminal", now, sha)
        try:
            human.decide(store, record.proposal_id, human.APPROVE if approved else human.REJECT,
                         by="human:terminal", shown_sha256=record.patch_sha256,
                         shown_preview_sha256=human.preview_sha256(record))  # fmt: skip
        except human.ApprovalRefused:
            pass  # decided on the page meanwhile (or no preview): the record decides
        return _from_record(proposal, store, gate_result.proposal_id, sha, digest, repo)
    if store is None or wait_s <= 0 or not gate_result.proposal_id:
        return Approval(INTERACTIVE, True, None, None, None, sha)  # pending
    if human.wait_for_decision(store, gate_result.proposal_id, wait_s) is None:
        return Approval(INTERACTIVE, True, None, None, None, sha)
    return _from_record(proposal, store, gate_result.proposal_id, sha, digest, repo)


def _record_is_for(proposal: Proposal, record: records.Proposal) -> bool:
    """The stored record describes the in-memory proposal the pipeline will apply."""
    if proposal.action == "adopt":
        t = proposal.target or {}
        return (
            record.action == "adopt"
            and record.patch_sha256 == patch_sha256(proposal)
            and record.resync == {"kind": t.get("kind"), "namespace": records.APP_NAMESPACE,
                                  "name": t.get("name")}
        )  # fmt: skip
    if proposal.action == "patch":
        return record.action == "patch" and record.patch_sha256 == patch_sha256(proposal)
    if proposal.action == "resync":
        t = proposal.target or {}
        return record.resync == {"kind": t.get("kind"), "namespace": records.APP_NAMESPACE,
                                 "name": t.get("name")}  # fmt: skip
    # revert: gated as its reverse diff, and only for the commit this proposal reverts
    return record.action == "patch" and record.revert_of == proposal.revert_sha


def _matches_git(record: records.Proposal, repo: Path | None) -> bool:
    """What apply would send now is what the person was shown (fail closed)."""
    try:
        from verify import config as p3_config

        return preview_mod.still_matches(record, repo or p3_config.manifests_repo())
    except Exception:  # noqa: BLE001
        return False


def _from_record(
    proposal: Proposal,
    store: records.ProposalStore,
    pid: str,
    sha: str,
    digest: str,
    repo: Path | None = None,
) -> Approval:
    record = store.load(pid)
    decided = record.approval or {}
    approved = (
        decided.get("decision") == human.APPROVE
        and human.is_unchanged_since_approval(record)
        and decided.get("patch_sha256") == record.patch_sha256
        and _record_is_for(proposal, record)
        and record.proposal_sha256 == digest
        and decided.get("proposal_sha256") == digest
        and _matches_git(record, repo)
    )
    return Approval(INTERACTIVE, True, approved, decided.get("by"), decided.get("at"), sha)
