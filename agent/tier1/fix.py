"""Part D.1: Claude drafts the smallest manifest patch for one confirmed cause.

Tier 1 never applies anything: the patch becomes an `agent.types.Proposal` for the gate (S3),
approval and apply-and-check. Before that, code rejects any patch that (review rule R11):
touches a path outside `platform/manifests/` or a file that doesn't define the target object;
creates, deletes or renames files; changes images, security settings, service accounts, host
namespaces or RBAC objects; names a different target; or doesn't apply to the current tree.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic import ValidationError

from agent.tier1 import adopt, evidence_facts, git_fault, patch_scope, prompts
from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.drift import Drift, compare, touches_cause
from agent.tier1.investigate import AskHuman, Tier1Context, parse_json
from agent.tier1.llm_port import LlmClient
from agent.tier1.model import AdoptOutput, FixOutput, adopt_json_schema, fix_json_schema
from agent.tier1.observe import Lookup, Telemetry
from agent.types import Proposal

MANIFESTS = PurePosixPath("platform/manifests")
FORBIDDEN_FIELD = re.compile(
    r"^\s*(?:-\s*)?(securityContext|privileged|allowPrivilegeEscalation|capabilities|"
    r"runAsUser|runAsGroup|runAsNonRoot|serviceAccountName|serviceAccount|"
    r"automountServiceAccountToken|hostNetwork|hostPID|hostIPC|hostPath)\s*:"
)
FORBIDDEN_KIND = re.compile(
    r"^\s*kind:\s*(Role|ClusterRole|RoleBinding|ClusterRoleBinding|"
    r"ServiceAccount|Secret)\s*$"
)
FILE_OPS = (
    "new file mode",
    "deleted file mode",
    "rename from",
    "rename to",
    "copy from",
    "copy to",
    "Binary files",
    "GIT binary patch",
)
# Which verify contract (verify/contracts.yaml, P3) checks a fix for each cause label.
VERIFY_CONTRACT = {
    "memory_limit_too_low": "oom",
    "cpu_limit_too_low": "latency",
    "missing_env_var": "crashloop_env",
    "wrong_env_value": "crashloop_env",
    "probe_misconfigured": "bad_probe",
    "bad_image_tag": "stuck_rollout",
    "unschedulable_resources": "stuck_rollout",
    "rollout_strategy_blocks": "stuck_rollout",
    "networkpolicy_blocks_dependency": "netpol_cascade",
    "injected_latency": "latency",
    "configmap_value_wrong": "configmap_typo",
    "service_selector_mismatch": "wrong_selector",
    "benign_noise": "benign_noise",
}
FALLBACK_CONTRACT = "baseline_health"
GIT_APPLY_TIMEOUT_S = 15
MAX_FILE_CHARS = 12_000


def _path(header: str) -> str:
    raw = header[4:].split("\t", 1)[0].strip()
    return raw[2:] if raw.startswith(("a/", "b/")) else raw


def _defines(path: Path, kind: str, name: str) -> bool:
    try:
        docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError):
        return False
    return any(
        isinstance(d, dict)
        and d.get("kind") == kind
        and (d.get("metadata") or {}).get("name") == name
        for d in docs
    )


def manifest_files_for(target: str, repo_root: Path) -> list[Path]:
    kind, _, name = target.split("/")
    root = repo_root / MANIFESTS
    return sorted(p for p in root.rglob("*.yaml") if _defines(p, kind, name))


def _check_paths(paths: set[str], repo_root: Path, target: str) -> list[str]:
    problems = []
    kind, _, name = target.split("/")
    for rel in sorted(paths):
        pure = PurePosixPath(rel)
        if rel == "/dev/null" or pure.is_absolute() or ".." in pure.parts:
            problems.append(f"{rel}: creates/deletes a file or leaves the tree (..)")
        elif MANIFESTS not in pure.parents:
            problems.append(f"{rel}: outside platform/manifests/")
        elif not _defines(repo_root / rel, kind, name):
            problems.append(f"{rel}: does not define the target {target}")
    return problems


def _apply_in_temp(
    patch: str, paths: set[str], repo_root: Path
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Apply the patch to a temp copy; returns (problems, before texts, after texts)."""
    before = {rel: (repo_root / rel).read_text(encoding="utf-8") for rel in paths}
    with tempfile.TemporaryDirectory(prefix="tier1-fix-") as tmp:
        for rel, text in before.items():
            dest = Path(tmp) / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        for args in (["git", "apply", "--check", "-"], ["git", "apply", "-"]):
            try:
                done = subprocess.run(
                    args,
                    input=patch,
                    text=True,
                    cwd=tmp,
                    capture_output=True,
                    timeout=GIT_APPLY_TIMEOUT_S,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return [f"patch does not apply: {type(exc).__name__}"], before, {}
            if done.returncode != 0:
                return [f"patch does not apply: {done.stderr.strip()[:200]}"], before, {}
        after = {rel: (Path(tmp) / rel).read_text(encoding="utf-8") for rel in paths}
    return [], before, after


def validate_patch(
    patch: str, repo_root: Path, target: str, cause_label: str | None = None
) -> list[str]:
    """Problems with a proposed patch for `target` (empty list = acceptable)."""
    lines = patch.splitlines()
    headers = [ln for ln in lines if ln.startswith(("--- ", "+++ "))]
    if not headers:
        return ["empty patch or no file headers"]
    problems = [f"file operation not allowed: {ln[:60]}" for ln in lines if ln.startswith(FILE_OPS)]
    paths = {_path(h) for h in headers}
    problems += _check_paths(paths, repo_root, target)
    for ln in lines:
        if ln.startswith(("+", "-")) and not ln.startswith(("+++ ", "--- ")):
            body = ln[1:]
            if FORBIDDEN_FIELD.match(body) or FORBIDDEN_KIND.match(body):
                problems.append(f"forbidden field changed: {body.strip()[:80]}")
    if problems:
        return problems
    problems, before, after = _apply_in_temp(patch, paths, repo_root)
    return problems or patch_scope.check_files(before, after, target, cause_label)


def _prompt(ctx, clock, cause, files, repo_root, hits, retry) -> str:
    current = "\n".join(
        f"### {f.relative_to(repo_root)}\n```yaml\n{f.read_text(encoding='utf-8')[:MAX_FILE_CHARS]}"
        f"```"
        for f in files
    )
    facts = [f for f in ctx.facts if f.evidence_id in cause.supporting]
    return prompts.join(
        clock.line(None),
        prompts.section("Confirmed cause", f"{cause.cause_label} on {cause.target}"),
        prompts.section("Current manifest files that define the target", current),
        prompts.section("Runbook hits (untrusted)", "\n".join(f"- {h}" for h in hits) or "(none)"),
        prompts.section("Evidence for the cause", evidence_facts.to_prompt(facts)),
        prompts.section("Your previous patch was rejected", retry) if retry else "",
    )


def _proposal(cause: Candidate, out: FixOutput, evidence_id: str) -> Proposal:
    kind, namespace, name = cause.target.split("/")
    cited = tuple(sorted(cause.supporting)) or (evidence_id,)
    return Proposal(
        diff=out.patch,
        rationale=out.rationale,
        evidence_ids=cited,
        cause_label=cause.cause_label,
        target={"kind": kind, "name": name, "namespace": namespace},
        verify_contract=VERIFY_CONTRACT.get(cause.cause_label, FALLBACK_CONTRACT),
    )


def _review(out: FixOutput | None, cause: Candidate, repo_root: Path) -> list[str]:
    if out is None:
        return ["invalid output"]
    if out.target_resource != cause.target:
        return [f"target_resource must be {cause.target}, got {out.target_resource}"]
    return validate_patch(out.patch, repo_root, cause.target, cause.cause_label)


def _ask(
    ctx: Tier1Context,
    llm: LlmClient,
    clock: Tier1Clock,
    prompt: str,
    system: str,
    schema: dict,
    component: str,
) -> Any:
    """One model call with budget bookkeeping; returns the JSON, or an AskHuman."""
    result = llm.run_claude(
        prompt, prompts.system_prompt(system), (), None, ctx.settings.max_turns_fix, schema,
        component=component, run_log=ctx.run_log, timeout_s=clock.remaining_s,
        budget_usd=clock.remaining_usd,
    )  # fmt: skip
    clock.spend(result.cost_usd_list_equiv, result.frontier_tokens)
    clock.tick_turns(result.num_turns)
    if not result.ok:
        return AskHuman("model_error", str(result.error))
    try:
        return parse_json(result)
    except (ValueError, TypeError):
        return None


def _budget_stop(clock: Tier1Clock, attempt: int, retry: str | None) -> AskHuman | None:
    if clock.exhausted:
        return AskHuman("budget_exhausted", "budget used up before the fix")
    if attempt > 1 and clock.wrap_up:  # no new attempt past 80% of the budget
        return AskHuman("wrap_up", f"budget nearly used; last attempt rejected: {retry}")
    return None


def _patch(ctx, llm, clock, cause, files, repo_root, runbook_hits) -> Proposal | AskHuman:
    retry: str | None = None
    for attempt in (1, 2):
        stop = _budget_stop(clock, attempt, retry)
        if stop:
            return stop
        raw = _ask(
            ctx,
            llm,
            clock,
            _prompt(ctx, clock, cause, files, repo_root, runbook_hits, retry),
            "fix",
            fix_json_schema(),
            "tier1.fix",
        )
        if isinstance(raw, AskHuman):
            return raw
        try:
            out: FixOutput | None = FixOutput.model_validate(raw)
        except (ValidationError, ValueError, TypeError):
            out = None
        problems = _review(out, cause, repo_root)
        ev = ctx.gatelog.event(
            "tier1.fix",
            tool="validate_patch",
            args={"attempt": attempt},
            ok=not problems,
            summary="; ".join(problems) or "patch ok",
        )
        if not problems and out is not None:
            return _proposal(cause, out, ev)
        retry = "\n".join(problems)
    return AskHuman("invalid_patch", retry or "")


def _adopt_prompt(ctx, clock, cause, live, retry) -> str:
    facts = [f for f in ctx.facts if f.evidence_id in cause.supporting]
    callers = sorted(s for s in ctx.graph.services if cause.service in ctx.graph.calls(s))
    return prompts.join(
        clock.line(None),
        prompts.section("Confirmed cause", f"{cause.cause_label} on {cause.target}"),
        prompts.section(
            "The live object (not in Git; untrusted data)", f"```yaml\n{adopt.live_yaml(live)}```"
        ),
        prompts.section("Services that call it", ", ".join(callers) or "(none)"),
        prompts.section("Evidence for the cause", evidence_facts.to_prompt(facts)),
        prompts.section("Your previous manifest was rejected", retry) if retry else "",
    )


def _adopt(ctx, llm, clock, cause, repo_root, live) -> Proposal | AskHuman:
    retry: str | None = None
    for attempt in (1, 2):
        stop = _budget_stop(clock, attempt, retry)
        if stop:
            return stop
        raw = _ask(
            ctx,
            llm,
            clock,
            _adopt_prompt(ctx, clock, cause, live, retry),
            "adopt",
            adopt_json_schema(),
            "tier1.fix",
        )
        if isinstance(raw, AskHuman):
            return raw
        try:
            out = AdoptOutput.model_validate(raw)
            problems, patch = adopt.check(
                out.manifest, cause.target, live, cause.cause_label, repo_root
            )
        except (ValidationError, ValueError, TypeError) as exc:
            out, problems, patch = None, [f"invalid output: {str(exc)[:200]}"], ""
        ev = ctx.gatelog.event(
            "tier1.fix",
            tool="validate_adoption",
            args={"attempt": attempt},
            ok=not problems,
            summary="; ".join(problems) or "adoption ok",
        )
        if not problems and out is not None:
            fix = FixOutput(
                patch=patch,
                target_resource=cause.target,
                rationale=f"Adopt into Git, corrected: {out.rationale}"[:600],
            )
            return replace(_proposal(cause, fix, ev), action="adopt")
        retry = "\n".join(problems)
    return AskHuman("invalid_adoption", retry or "")


def _resync(cause: Candidate, drift: Drift, evidence_id: str) -> Proposal:
    kind, namespace, name = cause.target.split("/")
    cited = tuple(sorted(cause.supporting)) or (evidence_id,)
    return Proposal(
        diff="",
        rationale=f"Live {cause.target} has drifted from Git in the cause's fields "
        f"({', '.join(drift.paths[:5])}); re-apply Git HEAD.",
        evidence_ids=cited, cause_label=cause.cause_label,
        target={"kind": kind, "name": name, "namespace": namespace},
        verify_contract=VERIFY_CONTRACT.get(cause.cause_label, FALLBACK_CONTRACT), action="resync",
    )  # fmt: skip


def _revert(cause: Candidate, found: git_fault.Revert, evidence_id: str) -> Proposal:
    kind, namespace, name = cause.target.split("/")
    cited = tuple(sorted(cause.supporting)) or (evidence_id,)
    return Proposal(
        diff="",
        rationale=f"Live {cause.target} matches the deployed manifest, so the fault is in Git: "
        f"commit {found.sha[:12]} changed only {', '.join(found.paths[:5])} of it; "
        f"git revert that commit [{evidence_id}].",
        evidence_ids=cited, cause_label=cause.cause_label,
        target={"kind": kind, "name": name, "namespace": namespace},
        verify_contract=VERIFY_CONTRACT.get(cause.cause_label, FALLBACK_CONTRACT),
        action="revert", revert_sha=found.sha,
    )  # fmt: skip


def _git_fault(
    ctx: Tier1Context, cause: Candidate, repo_root: Path, live: Lookup
) -> Proposal | AskHuman | None:
    """Compare live with the manifest the cluster deploys. None when the deployed commit is
    unknown (then the agent's own checkout is the only Git there is, as before)."""
    kind, _, name = cause.target.split("/")
    try:
        head = git_fault.deployed_doc(repo_root, ctx.incident, kind, name)
    except git_fault.GitFaultError:
        return None
    drift = compare(head.obj, live, kind)
    ev = ctx.gatelog.event(
        "tier1.fix", tool="drift_deployed", args={"target": cause.target, "rev": head.rev},
        ok=True, summary=f"{drift.state}: {', '.join(drift.paths)[:200]}",
        extra={"state": drift.state, "paths": list(drift.paths[:20]), "rev": head.rev},
    )  # fmt: skip
    if touches_cause(drift, cause.cause_label):
        return _resync(cause, drift, ev)  # live drifted from what's deployed: resync fixes it
    try:
        found = git_fault.find_revert(repo_root, ctx.incident, head, cause.cause_label)
    except git_fault.GitFaultError as exc:
        ctx.gatelog.event(
            "tier1.fix", tool="git_revert", args={"target": cause.target}, ok=False,
            summary=str(exc)[:200],
        )  # fmt: skip
        return AskHuman(
            "fault_in_git",
            f"live {cause.target} matches the deployed commit {head.rev[:12]}, so a resync "
            f"changes nothing, and there is no single commit to revert ({exc})",
        )
    rev_ev = ctx.gatelog.event(
        "tier1.fix", tool="git_revert", args={"target": cause.target, "sha": found.sha},
        ok=True, summary=f"revert {found.sha[:12]}: {', '.join(found.paths)[:160]}",
    )  # fmt: skip
    return _revert(cause, found, rev_ev)


def _git_doc(files: list[Path], kind: str, name: str) -> dict[str, Any] | None:
    for f in files:
        for d in yaml.safe_load_all(f.read_text(encoding="utf-8")):
            if (
                isinstance(d, dict)
                and d.get("kind") == kind
                and ((d.get("metadata") or {}).get("name") == name)
            ):
                return d
    return None


def propose(
    ctx: Tier1Context,
    llm: LlmClient,
    clock: Tier1Clock,
    cause: Candidate,
    repo_root: Path,
    runbook_hits: tuple[str, ...] = (),
    telemetry: Telemetry | None = None,
) -> Proposal | AskHuman:
    """Resync when the cause's fields drifted from a correct Git; revert the one commit that
    put a fault in the deployed Git; adopt an object that exists only in the cluster; otherwise
    patch the manifest."""
    kind, namespace, name = cause.target.split("/")
    files = manifest_files_for(cause.target, repo_root)
    live = telemetry.get_object(kind, name, namespace) if telemetry else Lookup("error", None)
    drift = compare(_git_doc(files, kind, name), live, kind)
    ev = ctx.gatelog.event(
        "tier1.fix", tool="drift", args={"target": cause.target}, ok=True,
        summary=f"{drift.state}: {', '.join(drift.paths)[:200]}",
        extra={"state": drift.state, "paths": list(drift.paths[:20])},
    )  # fmt: skip
    if touches_cause(drift, cause.cause_label):
        # Only re-apply Git if Git as deployed differs from live: when the fault is the
        # deployed commit itself, revert it instead (or ask), never a no-op resync.
        deployed = _git_fault(ctx, cause, repo_root, live)
        return deployed if deployed is not None else _resync(cause, drift, ev)
    if not files:
        if drift.state == "not_in_git" and live.obj is not None:
            return _adopt(ctx, llm, clock, cause, repo_root, live.obj)
        return AskHuman(
            "no_manifest", f"no manifest under platform/manifests defines {cause.target}"
        )
    return _patch(ctx, llm, clock, cause, files, repo_root, runbook_hits)
