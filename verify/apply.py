"""apply-and-check: the pipeline Sid's agent calls after a fix is approved.

1. Validate the patch: applies cleanly, only platform/manifests/, only Deployment,
   ConfigMap, Service or NetworkPolicy in boutique, creates and deletes nothing.
2. Snapshot the touched objects and system metrics (pre-fix state).
3. Commit on the run branch with a `Verdict-Incident: <id>` trailer (and a pod-template
   bump for readers of a changed ConfigMap, like a normal deploy).
4. Apply the commit's delta with the agent's kubeconfig (RBAC enforced by the API server).
5. Verify with the contract.
6. If verify fails (or the apply fails): undo, and confirm the pre-fix state is back.
   The original fault may still be there; that is the expected end state.
7. Write runs/<id>/apply.json and run-log lines.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import yaml

from verify import config, gitops, runner
from verify.applier import Applier, KubectlApplier
from verify.gitops import MANIFESTS_DIR, ObjKey
from verify.kube import KubeError
from verify.locking import held_cluster_lock
from verify.rollback import UndoResult, _write, summarize, undo
from verify.runner import ClusterEnv, iso_ms, utc_now
from verify.state import capture, key_str, object_deltas, stamped
from verify.targets import _reads_configmap

APPLY_SCHEMA = config.REPO_ROOT / "contracts" / "apply.schema.json"
SCHEMA_VERSION = "0.1"
ALLOW_ANY_BRANCH_ENV = "VERDICT_ALLOW_ANY_BRANCH"


@dataclass(frozen=True)
class PatchPlan:
    files: tuple[str, ...]
    changed: tuple[ObjKey, ...]
    config_readers: tuple[str, ...]
    refusals: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.refusals


@dataclass(frozen=True)
class ApplyResult:
    incident_id: str
    contract: str
    identity: str
    outcome: str  # rejected | apply_failed | verified | reverted | revert_failed
    applied: bool
    verified: bool | None
    reverted: bool
    back_to_prefix_state: bool | None
    commit: str | None
    revert_commit: str | None
    changed_objects: tuple[str, ...]
    restart_bumped: tuple[str, ...]
    refusals: tuple[str, ...]
    apply_errors: tuple[str, ...]
    verify: dict[str, Any] | None
    undo: dict[str, Any] | None
    patch_sha256: str
    started: str
    ended: str
    path: str | None = None

    def to_json(self) -> dict[str, Any]:
        doc = {k: v for k, v in self.__dict__.items() if k != "path"}
        doc = {k: list(v) if isinstance(v, tuple) else v for k, v in doc.items()}
        return {"schema_version": SCHEMA_VERSION, **doc}


# --- validation --------------------------------------------------------------------------


def _patch_files(repo: Path, patch: Path) -> list[str]:
    out = gitops.git(repo, "apply", "--numstat", str(patch))
    files = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            files.append(parts[2])
    return files


KUSTOMIZATION_NAMES = frozenset({"kustomization.yaml", "kustomization.yml", "Kustomization"})


def _docs_by_key(text: str) -> dict[tuple[str, str], dict[str, Any]]:
    docs = {}
    for doc in yaml.safe_load_all(text):
        if isinstance(doc, dict) and "kind" in doc:
            docs[(doc["kind"], (doc.get("metadata") or {}).get("name", ""))] = doc
    return docs


def _file_refusals(
    repo: Path, tmp: Path, files: list[str], changed: tuple[ObjKey, ...]
) -> list[str]:
    """Every edited source document must be one of the changed rendered objects, of an
    allowed kind. Otherwise a valid edit could carry an unrendered file (an RBAC file, a
    Secret manifest kustomize doesn't reference) into the commit."""
    rendered = {(k[0], k[2]) for k in changed}
    refusals = []
    for rel in files:
        if Path(rel).name in KUSTOMIZATION_NAMES:
            refusals.append(f"{rel}: fixes may not change kustomizations")
            continue
        before_text = gitops.git(repo, "show", f"HEAD:{rel}", check=False)
        after_path = tmp / rel
        if not before_text or not after_path.exists():
            refusals.append(f"{rel}: fixes may not add or delete files")
            continue
        try:
            before, after = _docs_by_key(before_text), _docs_by_key(after_path.read_text())
        except yaml.YAMLError as exc:
            refusals.append(f"{rel}: not valid YAML after the patch ({exc})")
            continue
        if before.keys() != after.keys():
            refusals.append(f"{rel}: fixes may not add, remove or rename documents")
            continue
        for key in sorted(k for k in after if after[k] != before[k]):
            if key[0] not in config.ALLOWED_FIX_KINDS:
                refusals.append(f"{rel}: {key[0]} {key[1]} is not a kind a fix may change")
            elif key not in rendered:
                refusals.append(
                    f"{rel}: {key[0]} {key[1]} is not part of the rendered "
                    f"{config.APP_NAMESPACE} manifests"
                )
    return refusals


def validate_patch(repo: Path, patch_path: Path) -> PatchPlan:
    refusals: list[str] = []
    if not patch_path.exists() or not patch_path.read_text(encoding="utf-8").strip():
        return PatchPlan((), (), (), ("patch file is missing or empty",))
    try:
        files = _patch_files(repo, patch_path)
    except gitops.GitError as exc:
        return PatchPlan((), (), (), (f"not a valid patch: {exc}",))
    outside = [f for f in files if not f.startswith(MANIFESTS_DIR + "/")]
    if outside:
        refusals.append(f"touches files outside platform/manifests: {outside}")
    if not gitops.is_clean(repo):
        refusals.append("platform/manifests has uncommitted changes in the run checkout")
    check = subprocess.run(
        ["git", "-C", str(repo), "apply", "--check", str(patch_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode != 0:
        refusals.append(f"patch does not apply cleanly: {check.stderr.strip()}")
    if refusals:
        return PatchPlan(tuple(files), (), (), tuple(refusals))

    before = gitops.render(repo, "HEAD").objects
    with _patched_tree(repo, patch_path) as tmp:
        after = gitops.parse_objects(gitops._kustomize(tmp / MANIFESTS_DIR))
        for key in sorted(after.keys() - before.keys()):
            refusals.append(f"would create {key_str(key)} (fixes may not create objects)")
        for key in sorted(before.keys() - after.keys()):
            refusals.append(f"would delete {key_str(key)} (fixes may not delete objects)")
        changed = tuple(sorted(k for k in before.keys() & after.keys() if before[k] != after[k]))
        for kind, namespace, name in changed:
            if kind not in config.ALLOWED_FIX_KINDS:
                refusals.append(
                    f"{kind} {namespace}/{name}: a fix may only change "
                    f"{sorted(config.ALLOWED_FIX_KINDS)}"
                )
            elif namespace != config.APP_NAMESPACE:
                refusals.append(
                    f"{kind} {namespace}/{name} is outside namespace {config.APP_NAMESPACE}"
                )
        refusals += _file_refusals(repo, tmp, files, changed)
    if not changed and not refusals:
        refusals.append("patch changes no rendered object")
    cms = {name for kind, _, name in changed if kind == "ConfigMap"}
    readers = sorted(
        key[2]
        for key, obj in after.items()
        if key[0] == "Deployment"
        and key[1] == config.APP_NAMESPACE
        and any(_reads_configmap(obj, cm) for cm in cms)
    )
    return PatchPlan(tuple(files), changed, tuple(readers), tuple(refusals))


@contextmanager
def _patched_tree(repo: Path, patch: Path) -> Iterator[Path]:
    """platform/manifests at HEAD with the patch applied, in a temp dir."""
    archive = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", "HEAD", MANIFESTS_DIR],
        capture_output=True,
        timeout=gitops.GIT_TIMEOUT_S,
        check=True,
    )
    with tempfile.TemporaryDirectory(prefix="verify-patch-") as tmp:
        with tarfile.open(fileobj=BytesIO(archive.stdout)) as tar:
            tar.extractall(tmp, filter="data")
        subprocess.run(
            ["git", "apply", str(patch.resolve())],
            cwd=tmp,
            check=True,
            capture_output=True,
            timeout=gitops.GIT_TIMEOUT_S,
        )
        yield Path(tmp)


# --- restart bump ------------------------------------------------------------------------


def _config_hash(rendered: dict[ObjKey, dict[str, Any]], deployment: dict[str, Any]) -> str:
    data = {
        key[2]: obj.get("data", {})
        for key, obj in sorted(rendered.items())
        if key[0] == "ConfigMap" and _reads_configmap(deployment, key[2])
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]


def bump_readers(repo: Path, readers: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """Set the verdict/config-hash pod-template annotation on each reader Deployment in
    its source file, so the rollout restarts pods onto the new ConfigMap values."""
    from ruamel.yaml import YAML as RoundTripYAML

    if not readers:
        return [], []
    rendered = gitops.render(repo, None).objects
    files: list[str] = []
    rt = RoundTripYAML()
    rt.preserve_quotes = True
    bumped = []
    for path in sorted((repo / MANIFESTS_DIR).rglob("*.y*ml")):
        docs = list(rt.load_all(path.read_text(encoding="utf-8")))
        touched = False
        for doc in docs:
            if not isinstance(doc, dict) or doc.get("kind") != "Deployment":
                continue
            name = doc.get("metadata", {}).get("name")
            if name not in readers:
                continue
            value = _config_hash(rendered, rendered[("Deployment", config.APP_NAMESPACE, name)])
            meta = doc["spec"]["template"].setdefault("metadata", {})
            meta.setdefault("annotations", {})[config.CONFIG_HASH_ANNOTATION] = value
            touched = True
            bumped.append(name)
        if touched:
            with path.open("w", encoding="utf-8") as fh:
                rt.dump_all(docs, fh)
            files.append(str(path.relative_to(repo)))
    missing = sorted(set(readers) - set(bumped))
    if missing:
        raise RuntimeError(f"could not find source files for Deployments {missing}")
    return sorted(bumped), files


# --- the pipeline ------------------------------------------------------------------------


def _branch_refusal(repo: Path) -> str | None:
    branch = gitops.current_branch(repo)
    if branch.startswith("run/") or os.environ.get(ALLOW_ANY_BRANCH_ENV) == "1":
        return None
    return (
        f"refusing to commit on branch {branch!r}: fixes go on a run/<run_id> branch "
        f"(set {ALLOW_ANY_BRANCH_ENV}=1 to override)"
    )


def _preflight(
    contract: str,
    incident_id: str,
    identity: str,
    targets: tuple[str, ...],
    window_s: float,
    timeout_s: float,
    poll_s: float,
    message: str | None,
) -> None:
    """Everything that can be wrong with the request, checked before anything changes, so
    a bad argument can never leave an unverified fix applied."""
    from verify.contracts import get_contract
    from verify.targets import parse_target

    if identity not in ("patcher", "baseline"):
        raise ValueError("identity must be 'patcher' or 'baseline'")
    runner._validate_args(incident_id, window_s, timeout_s, poll_s)
    get_contract(contract)
    for target in targets:
        parse_target(target)
    if message is not None:
        gitops.check_message(message)


def apply_and_check(
    patch_path: Path | str,
    contract: str,
    incident_id: str,
    identity: str = "patcher",
    targets: tuple[str, ...] = (),
    window_s: float = config.DEFAULT_WINDOW_S,
    timeout_s: float = config.DEFAULT_TIMEOUT_S,
    *,
    message: str | None = None,
    repo: Path | None = None,
    env: ClusterEnv | None = None,
    applier: Applier | None = None,
    poll_s: float = config.DEFAULT_POLL_S,
    settle_window_s: float = 30,
    settle_timeout_s: float = 300,
    clock: Callable[[], datetime] = utc_now,
    sleep: Callable[[float], None] = time.sleep,
) -> ApplyResult:
    targets = tuple(targets)
    _preflight(contract, incident_id, identity, targets, window_s, timeout_s, poll_s, message)
    patch_path = Path(patch_path)
    repo = repo or config.manifests_repo()
    started = clock()
    patch_sha = hashlib.sha256(patch_path.read_bytes()).hexdigest() if patch_path.exists() else ""
    base = dict(
        incident_id=incident_id,
        contract=contract,
        identity=identity,
        patch_sha256=patch_sha,
        started=iso_ms(started),
    )

    branch_refusal = _branch_refusal(repo)
    plan = validate_patch(repo, patch_path)
    refusals = ((branch_refusal,) if branch_refusal else ()) + plan.refusals
    if refusals:
        return _finish(_result(base, "rejected", plan, refusals=refusals), clock, started)

    env = env or ClusterEnv.live(repo)
    applier = applier or KubectlApplier()
    with held_cluster_lock(f"verify apply-and-check {incident_id}"):
        touched = sorted(
            {*plan.changed, *(("Deployment", config.APP_NAMESPACE, d) for d in plan.config_readers)}
        )
        prefix = {
            "objects": capture(env.kube, touched),
            "metrics": _metrics_or_none(env),
            "taken_at": iso_ms(clock()),
        }
        commit, bumped = _commit(repo, patch_path, plan, message, incident_id)
        _save_prefix(incident_id, commit, prefix)
        _log(
            incident_id,
            "verify.commit",
            {"commit": commit},
            True,
            f"committed {commit[:10]} ({len(plan.changed)} objects)",
            started,
            clock,
        )

        errors: list[str] = []
        verify_result = None
        interrupted: BaseException | None = None
        try:
            errors = _apply_commit(repo, commit, identity, applier)
            _log(
                incident_id,
                "verify.apply",
                {"commit": commit, "as": identity},
                not errors,
                f"applied as {identity}" if not errors else f"apply failed: {errors[0]}"[:300],
                started,
                clock,
            )
            if not errors:
                verify_result = runner.run(
                    contract,
                    incident_id,
                    _verify_targets(targets, plan, incident_id),
                    window_s,
                    timeout_s,
                    poll_s=poll_s,
                    env=env,
                    clock=clock,
                    sleep=sleep,
                )
        except Exception as exc:  # noqa: BLE001 - anything after the commit must roll back
            errors.append(f"{type(exc).__name__}: {exc}")
        except BaseException as exc:  # Ctrl-C: still roll back, then re-raise
            errors.append(f"interrupted: {type(exc).__name__}")
            interrupted = exc

        undo_result: UndoResult | None = None
        if errors or not verify_result.passed:
            undo_result = undo(
                commit,
                incident_id,
                prefix=prefix,
                repo=repo,
                env=env,
                applier=applier,
                settle_window_s=settle_window_s,
                settle_timeout_s=settle_timeout_s,
                poll_s=poll_s,
                clock=clock,
                sleep=sleep,
            )
    if interrupted is not None:
        raise interrupted

    rolled_back = undo_result is not None and undo_result.complete
    if verify_result is not None and verify_result.passed:
        outcome = "verified"
    elif errors:
        outcome = "apply_failed" if rolled_back else "revert_failed"
    else:
        outcome = "reverted" if rolled_back else "revert_failed"
    result = _result(
        base,
        outcome,
        plan,
        commit=commit,
        bumped=bumped,
        errors=errors,
        verify_result=verify_result,
        undo_result=undo_result,
    )
    return _finish(result, clock, started)


def _commit(
    repo: Path, patch_path: Path, plan: PatchPlan, message: str | None, incident_id: str
) -> tuple[str, list[str]]:
    """git apply + restart bump + commit exactly those files. On any failure the run
    checkout is put back as it was (validate_patch required it clean)."""
    try:
        gitops.git(repo, "apply", str(patch_path.resolve()))
        bumped, bump_files = bump_readers(repo, plan.config_readers)
        files = sorted({*plan.files, *bump_files})
        commit = gitops.commit_files(
            repo, message or f"verdict: apply fix for {incident_id}", incident_id, files
        )
        return commit, bumped
    except BaseException:
        gitops.git(repo, "reset", "-q", "--", MANIFESTS_DIR, check=False)
        gitops.git(repo, "checkout", "-q", "--", MANIFESTS_DIR, check=False)
        raise


def _apply_commit(repo: Path, commit: str, identity: str, applier: Applier) -> list[str]:
    for key, patch in object_deltas(repo, f"{commit}^", commit):
        try:
            applier.patch(key, stamped(patch, commit), identity)
        except KubeError as exc:
            return [str(exc)]
    return []


def _verify_targets(targets: tuple[str, ...], plan: PatchPlan, incident_id: str) -> tuple[str, ...]:
    """The caller's targets, the changed objects, and what the incident itself is about
    (from the incident builder's incident.json, not from the agent), so a fix to the
    wrong object can't verify by only checking itself."""
    from verify.targets import incident_targets

    incident = runner._load_json(config.run_dir(incident_id) / "incident.json")
    from_incident = incident_targets(incident) if incident else ()
    return tuple(dict.fromkeys([*targets, *map(key_str, plan.changed), *from_incident]))


def _result(
    base: dict,
    outcome: str,
    plan: PatchPlan,
    *,
    refusals: tuple[str, ...] = (),
    commit: str | None = None,
    bumped: list[str] | None = None,
    errors: list[str] | None = None,
    verify_result=None,
    undo_result: UndoResult | None = None,
) -> ApplyResult:
    return ApplyResult(
        **base,
        outcome=outcome,
        applied=commit is not None and not errors,
        verified=None if verify_result is None else verify_result.passed,
        reverted=bool(undo_result and undo_result.reverted),
        back_to_prefix_state=undo_result.back_to_prefix_state if undo_result else None,
        commit=commit,
        revert_commit=undo_result.revert_commit if undo_result else None,
        changed_objects=tuple(map(key_str, plan.changed)),
        restart_bumped=tuple(bumped or ()),
        refusals=refusals,
        apply_errors=tuple(errors or ()),
        verify=summarize(verify_result),
        undo=_undo_summary(undo_result),
        ended="",
    )


def _metrics_or_none(env: ClusterEnv) -> dict[str, dict[str, float]] | None:
    from verify.snapshot import metrics_now

    try:
        return metrics_now(env)
    except Exception:  # noqa: BLE001 - recorded as "not compared" in undo.json
        return None


def _save_prefix(incident_id: str, commit: str, prefix: dict[str, Any]) -> None:
    path = config.run_dir(incident_id) / "prefix.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"commit": commit, **prefix}, indent=2) + "\n", encoding="utf-8")


def _undo_summary(result: UndoResult | None) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "revert_commit": result.revert_commit,
        "complete": result.complete,
        "back_to_prefix_state": result.back_to_prefix_state,
        "state_diffs": list(result.state_diffs),
        "metrics_no_worse": result.metrics_no_worse,
        "metrics_detail": result.metrics_detail,
        "path": result.path,
    }


def _log(
    incident_id: str,
    tool: str,
    args: dict,
    ok: bool,
    summary: str,
    started: datetime,
    clock: Callable[[], datetime],
) -> None:
    runner.write_runlog(
        incident_id, tool, args, ok, summary, (clock() - started).total_seconds() * 1000
    )


def _finish(result: ApplyResult, clock: Callable[[], datetime], started: datetime) -> ApplyResult:
    final = ApplyResult(**{**result.__dict__, "ended": iso_ms(clock())})
    path = config.run_dir(result.incident_id) / "apply.json"
    _write(final.to_json(), path, APPLY_SCHEMA)
    summary = f"apply-and-check: {final.outcome}"
    if final.refusals:
        summary += f" ({final.refusals[0]})"
    _log(
        result.incident_id,
        "verify.apply_and_check",
        {"contract": result.contract, "as": result.identity, "patch_sha256": result.patch_sha256},
        final.outcome == "verified",
        summary[:300],
        started,
        clock,
    )
    return ApplyResult(**{**final.__dict__, "path": str(path)})
