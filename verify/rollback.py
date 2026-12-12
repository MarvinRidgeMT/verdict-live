"""Undo a fix commit, and re-sync drift.

undo: `git revert` the incident's commit on the run branch, apply the inverse delta of
that commit (only the fields it changed, as admin), then confirm the touched objects are
back to their pre-fix state and system metrics are no worse than before the fix. It does
NOT require baseline_health: after reverting a bad fix the original fault is expected to
still be there. Safe to run twice; refuses commits that aren't from this incident.

Why the inverse delta instead of `make sync`: sync takes the cluster lock in a child
process (the eval already holds it, so it would deadlock), and a full sync would also wipe
out a drift fault, leaving the system *different* from before the fix.

resync: server-side apply of Git HEAD over the live objects (force conflicts), for drift.
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from verify import config, gitops, runner
from verify.applier import Applier, KubectlApplier
from verify.checks import metrics_config
from verify.kube import KubeError, get_object
from verify.locking import held_cluster_lock
from verify.runner import ClusterEnv, iso_ms, require_signing_key, utc_now, write_signed
from verify.smp import restrict
from verify.state import (
    already_at,
    diff_against,
    key_str,
    object_deltas,
    restore_patch,
    stamped,
)
from verify.targets import parse_target

UNDO_SCHEMA = config.REPO_ROOT / "contracts" / "undo.schema.json"
RESYNC_SCHEMA = config.REPO_ROOT / "contracts" / "resync.schema.json"
SCHEMA_VERSION = "0.1"


class UndoRefused(RuntimeError):
    """The commit isn't this incident's, isn't on the run branch, or touches other files."""


@dataclass(frozen=True)
class UndoResult:
    incident_id: str
    commit: str
    revert_commit: str | None
    already_reverted: bool
    reverted: bool
    complete: bool
    inverse_applied: tuple[str, ...]
    skipped: tuple[str, ...]
    apply_errors: tuple[str, ...]
    back_to_prefix_state: bool
    prefix_source: str
    state_diffs: tuple[str, ...]
    metrics_no_worse: bool | None
    metrics_detail: str
    started: str
    ended: str
    path: str | None = None

    def to_json(self) -> dict[str, Any]:
        doc = {k: v for k, v in self.__dict__.items() if k != "path"}
        doc = {k: list(v) if isinstance(v, tuple) else v for k, v in doc.items()}
        return {"schema_version": SCHEMA_VERSION, **doc}


def load_prefix(incident_id: str, commit: str) -> dict[str, Any] | None:
    path = config.run_dir(incident_id) / "prefix.json"
    if not path.exists():
        return None
    prefix = json.loads(path.read_text(encoding="utf-8"))
    return prefix if prefix.get("commit") == commit else None


def _guard(repo: Path, sha: str, incident_id: str) -> None:
    if not gitops.belongs_to_incident(repo, sha, incident_id):
        raise UndoRefused(
            f"commit {sha[:12]} is not from incident {incident_id} "
            f"(no '{config.INCIDENT_TRAILER}: {incident_id}' trailer)"
        )
    if not gitops.is_ancestor(repo, sha):
        raise UndoRefused(f"commit {sha[:12]} is not on the current branch of {repo}")
    outside = [
        f for f in gitops.files_changed(repo, sha) if not f.startswith(gitops.MANIFESTS_DIR + "/")
    ]
    if outside:
        raise UndoRefused(f"commit {sha[:12]} touches files outside platform/manifests: {outside}")


def metrics_no_worse(
    prefix: dict[str, dict[str, float]], now: dict[str, dict[str, float]], min_rps: float = 0.02
) -> tuple[bool, str]:
    t = metrics_config()["thresholds"]
    margin, factor, slack = (
        t["error_margin_vs_snapshot"],
        t["latency_factor_vs_snapshot"],
        t["latency_slack_ms"],
    )
    worse = []
    for svc, rate in sorted(prefix.get("rps", {}).items()):
        if rate < min_rps:
            continue
        if now.get("rps", {}).get(svc, 0.0) < min_rps:
            worse.append(f"{svc}: no traffic (had {rate:.2g} rps)")
            continue
        err_pre = prefix.get("error_ratio", {}).get(svc, 0.0)
        err_now = now.get("error_ratio", {}).get(svc, 0.0)
        if err_now > err_pre + margin:
            worse.append(f"{svc}: errors {err_now:.1%} vs {err_pre:.1%} before")
        p_pre, p_now = prefix.get("p95_ms", {}).get(svc), now.get("p95_ms", {}).get(svc)
        if p_pre is not None and p_now is not None and p_now > p_pre * factor + slack:
            worse.append(f"{svc}: p95 {p_now:.0f}ms vs {p_pre:.0f}ms before")
    return (not worse, "; ".join(worse) or "no service worse than before the fix")


def _settle_metrics(
    env: ClusterEnv,
    prefix_metrics: dict | None,
    window_s: float,
    timeout_s: float,
    poll_s: float,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
) -> tuple[bool | None, str]:
    if not prefix_metrics:
        return None, "no pre-fix metrics snapshot; not compared"
    from verify.snapshot import metrics_now

    start, streak = clock(), None
    while True:
        now = clock()
        try:
            ok, detail = metrics_no_worse(prefix_metrics, metrics_now(env))
        except Exception as exc:  # noqa: BLE001 - unreachable Prometheus is "unknown"
            ok, detail = False, f"error reading metrics: {exc}"
        streak = (streak or now) if ok else None
        if ok and (now - streak).total_seconds() >= window_s:
            return True, detail
        if (now - start).total_seconds() >= timeout_s:
            return False, detail
        sleep(poll_s)


def undo(
    commit: str,
    incident_id: str,
    *,
    prefix: dict[str, Any] | None = None,
    repo: Path | None = None,
    env: ClusterEnv | None = None,
    applier: Applier | None = None,
    settle_window_s: float = 30,
    settle_timeout_s: float = 300,
    poll_s: float = config.DEFAULT_POLL_S,
    clock: Callable[[], datetime] = utc_now,
    sleep: Callable[[float], None] = time.sleep,
    out: Path | None = None,
) -> UndoResult:
    config.check_incident_id(incident_id)
    require_signing_key()  # before any Git or cluster change: the receipt must be signable
    repo = repo or config.manifests_repo()
    started = clock()
    sha = gitops.resolve_commit(repo, commit)
    _guard(repo, sha, incident_id)
    env = env or ClusterEnv.live(repo)
    applier = applier or KubectlApplier()
    prefix = prefix or load_prefix(incident_id, sha)

    errors: list[str] = []
    applied: list[str] = []
    skipped: list[str] = []
    forward = dict(object_deltas(repo, f"{sha}^", sha, adoption=True))
    inverse = dict(object_deltas(repo, sha, f"{sha}^", adoption=True))
    prefix_objects = (prefix or {}).get("objects") or {}
    with held_cluster_lock(f"verify undo {incident_id}"):
        existing = gitops.find_revert(repo, sha, incident_id)
        try:
            revert_sha = existing or gitops.revert(repo, sha, incident_id)
        except gitops.GitError as exc:
            revert_sha, errors = None, [f"git revert failed: {exc}"]
        for key, fwd in forward.items() if revert_sha else ():
            # Best effort per object: one failure (timeout, refused write) must not stop
            # the rest from being restored, and must end as an incomplete result.
            try:
                if key not in inverse and prefix_objects.get(key_str(key)) is None:
                    # adopted in this commit: only the pre-fix snapshot can restore it
                    raise RuntimeError("adopted object has no pre-fix snapshot to restore")
                patch, why = _undo_patch(
                    env,
                    key,
                    fwd,
                    inverse.get(key, {}),
                    prefix_objects.get(key_str(key)),
                    existing is not None,
                )
                if patch is None:
                    skipped.append(f"{key_str(key)}: {why}")
                    continue
                applier.patch(key, stamped(patch, revert_sha), None)
                applied.append(key_str(key))
            except Exception as exc:  # noqa: BLE001 - recorded, never swallowed
                errors.append(f"{key_str(key)}: {_safe_error(exc)}")

    try:
        if prefix_objects:
            source, diffs = "pre-fix snapshot", diff_against(env.kube, prefix_objects)
        else:
            source = "git parent of the commit"
            diffs = [
                key_str(k)
                for k, p in inverse.items()
                if not already_at(get_object(env.kube, k[0], k[1], k[2]), p)
            ]
    except Exception as exc:  # noqa: BLE001 - unknown state is not "back to pre-fix"
        source = "pre-fix snapshot" if prefix_objects else "git parent of the commit"
        diffs = [f"could not read the live state: {_safe_error(exc)}"]
    try:
        no_worse, detail = _settle_metrics(
            env,
            (prefix or {}).get("metrics"),
            settle_window_s,
            settle_timeout_s,
            poll_s,
            clock,
            sleep,
        )
    except Exception as exc:  # noqa: BLE001 - keep the result (and the revert sha)
        no_worse, detail = False, f"could not compare metrics: {_safe_error(exc)}"
    result = UndoResult(
        incident_id=incident_id,
        commit=sha,
        revert_commit=revert_sha,
        already_reverted=existing is not None,
        reverted=revert_sha is not None and not errors,
        complete=revert_sha is not None and not errors and not diffs and no_worse is not False,
        inverse_applied=tuple(applied),
        skipped=tuple(skipped),
        apply_errors=tuple(errors),
        back_to_prefix_state=revert_sha is not None and not errors and not diffs,
        prefix_source=source,
        state_diffs=tuple(diffs),
        metrics_no_worse=no_worse,
        metrics_detail=detail,
        started=iso_ms(started),
        ended=iso_ms(clock()),
    )
    path = out or config.run_dir(incident_id) / "undo.json"
    _write(result.to_json(), path, UNDO_SCHEMA)
    summary = (
        f"undo {sha[:10]}: reverted={result.reverted} "
        f"back_to_prefix={result.back_to_prefix_state} no_worse={no_worse}"
    )
    runner.write_runlog(
        incident_id,
        "verify.undo",
        {"commit": sha},
        result.complete,
        summary,
        (clock() - started).total_seconds() * 1000,
    )
    return UndoResult(**{**result.__dict__, "path": str(path)})


def _safe_error(exc: BaseException) -> str:
    """Our own errors are already redacted; for anything else, the type only (a
    TimeoutExpired's text repeats the full command line, patch body included)."""
    if isinstance(exc, (KubeError, gitops.GitError)):
        return str(exc)[:500]
    return type(exc).__name__


def _undo_patch(
    env: ClusterEnv,
    key: tuple[str, str, str],
    forward: dict[str, Any],
    inverse: dict[str, Any],
    prefix_obj: dict[str, Any] | None,
    already_reverted: bool,
) -> tuple[dict[str, Any] | None, str]:
    """What to write to undo one object, or (None, why not).

    Only an object that still carries the fix's values is touched on a repeat undo, so
    running undo again never clobbers a later fix. With a pre-fix snapshot the object is
    restored to it on the paths the fix touched (a drift fault in the same field comes back
    too); without one, the commit's own changes are inverted.
    """
    live = get_object(env.kube, key[0], key[1], key[2])
    if live is None:
        return None, "not in the cluster"
    carries_fix = already_at(live, forward)
    if not carries_fix and (already_reverted or prefix_obj is None):
        return None, "does not carry the fix (never applied, or changed since)"
    # Only the paths the fix touched: a retry after a crash must not undo a later change
    # to another field of the same object.
    patch = (
        restrict(restore_patch(live, prefix_obj), forward) if prefix_obj is not None else inverse
    )
    return (patch, "") if patch else (None, "already at the pre-fix state")


def _write(doc: dict[str, Any], path: Path, schema: Path) -> None:
    write_signed(doc, path, schema)


# --- resync ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ResyncResult:
    incident_id: str
    identity: str
    head: str
    applied: tuple[str, ...]
    errors: tuple[str, ...]
    drift_free: bool | None
    verify: dict[str, Any] | None
    passed: bool
    started: str
    ended: str
    path: str | None = None

    def to_json(self) -> dict[str, Any]:
        doc = {k: v for k, v in self.__dict__.items() if k != "path"}
        doc = {k: list(v) if isinstance(v, tuple) else v for k, v in doc.items()}
        return {"schema_version": SCHEMA_VERSION, **doc}


def resync(
    incident_id: str,
    identity: str = "patcher",
    targets: tuple[str, ...] = (),
    contract: str | None = None,
    *,
    repo: Path | None = None,
    env: ClusterEnv | None = None,
    applier: Applier | None = None,
    window_s: float = config.DEFAULT_WINDOW_S,
    timeout_s: float = config.DEFAULT_TIMEOUT_S,
    poll_s: float = config.DEFAULT_POLL_S,
    clock: Callable[[], datetime] = utc_now,
    sleep: Callable[[float], None] = time.sleep,
    out: Path | None = None,
) -> ResyncResult:
    """Re-apply Git HEAD (server-side apply, force conflicts) so live matches Git, then
    verify: the given contract, or drift-free on the re-applied objects. A target that is
    not in Git (a live-only object) is an error, never silently skipped."""
    config.check_incident_id(incident_id)
    require_signing_key()  # before any Git or cluster change: the receipt must be signable
    repo = repo or config.manifests_repo()
    started = clock()
    env = env or ClusterEnv.live(repo)
    applier = applier or KubectlApplier()
    rendered = gitops.render(repo, "HEAD")
    if targets:
        refs = [parse_target(t) for t in targets]
        keys = [(r.kind, r.namespace, r.name) for r in refs]
    else:
        keys = [
            k
            for k in rendered.objects
            if k[0] in config.ALLOWED_FIX_KINDS and k[1] == config.APP_NAMESPACE
        ]
    missing = sorted(k for k in keys if k not in rendered.objects)
    keys = sorted(k for k in keys if k in rendered.objects)
    who = None if identity == "admin" else identity
    applied: list[str] = []
    errors = [
        f"not in Git: {key_str(k)} (a live-only object cannot be re-synced; ask a human)"
        for k in missing
    ]
    if not keys and not missing:
        errors.append("nothing to re-sync: no targets in Git")
    with held_cluster_lock(f"verify resync {incident_id}"):
        for key in keys:
            obj = copy.deepcopy(rendered.objects[key])
            obj.setdefault("metadata", {}).setdefault("annotations", {})[
                config.COMMIT_ANNOTATION
            ] = rendered.ref
            try:
                applier.server_side_apply(obj, who)
                applied.append(key_str(key))
            except KubeError as exc:
                errors.append(str(exc))

    verify_summary, drift_ok = None, None
    if contract:
        result = runner.run(
            contract,
            incident_id,
            tuple(applied) or targets,
            window_s,
            timeout_s,
            poll_s=poll_s,
            env=env,
            clock=clock,
            sleep=sleep,
            fix_commit=rendered.ref,  # the HEAD that was synced and is being verified
        )
        verify_summary = summarize(result)
        passed = result.passed and not errors
    else:
        reports = env.drift(keys)
        drift_ok = not any(r.drifted for r in reports)
        passed = drift_ok and not errors
    result_doc = ResyncResult(
        incident_id=incident_id,
        identity=identity,
        head=rendered.ref,
        applied=tuple(applied),
        errors=tuple(errors),
        drift_free=drift_ok,
        verify=verify_summary,
        passed=passed,
        started=iso_ms(started),
        ended=iso_ms(clock()),
    )
    path = out or config.run_dir(incident_id) / "resync.json"
    _write(result_doc.to_json(), path, RESYNC_SCHEMA)
    runner.write_runlog(
        incident_id,
        "verify.resync",
        {"targets": list(targets), "as": identity},
        passed,
        f"resync {len(applied)} objects as {identity}: passed={passed}",
        (clock() - started).total_seconds() * 1000,
    )
    return ResyncResult(**{**result_doc.__dict__, "path": str(path)})


def summarize(result: runner.VerifyResult | None) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "contract": result.contract,
        "pass": result.passed,
        "failed_checks": result.failed_checks,
        "reason": result.reason,
        "path": result.path,
    }
