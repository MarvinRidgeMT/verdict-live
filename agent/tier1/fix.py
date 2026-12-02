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
from pathlib import Path, PurePosixPath

import yaml
from pydantic import ValidationError

from agent.tier1 import evidence_facts, patch_scope, prompts
from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.investigate import AskHuman, Tier1Context, parse_json
from agent.tier1.llm_port import LlmClient
from agent.tier1.model import FixOutput, fix_json_schema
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


def propose(
    ctx: Tier1Context,
    llm: LlmClient,
    clock: Tier1Clock,
    cause: Candidate,
    repo_root: Path,
    runbook_hits: tuple[str, ...] = (),
) -> Proposal | AskHuman:
    files = manifest_files_for(cause.target, repo_root)
    if not files:
        return AskHuman(
            "no_manifest", f"no manifest under platform/manifests defines {cause.target}"
        )
    retry: str | None = None
    for attempt in (1, 2):
        if clock.exhausted:
            return AskHuman("budget_exhausted", "budget used up before the fix")
        if attempt > 1 and clock.wrap_up:  # no new patch attempt past 80% of the budget
            return AskHuman("wrap_up", f"budget nearly used; last patch rejected: {retry}")
        result = llm.run_claude(
            _prompt(ctx, clock, cause, files, repo_root, runbook_hits, retry),
            prompts.system_prompt("fix"),
            (),
            None,
            ctx.settings.max_turns_fix,
            fix_json_schema(),
            component="tier1.fix",
            run_log=ctx.run_log,
            timeout_s=clock.remaining_s,
            budget_usd=clock.remaining_usd,
        )
        clock.spend(result.cost_usd_list_equiv, result.frontier_tokens)
        clock.tick_turns(result.num_turns)
        if not result.ok:
            return AskHuman("model_error", str(result.error))
        try:
            out: FixOutput | None = FixOutput.model_validate(parse_json(result))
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
