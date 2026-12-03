"""inject / clear orchestration.

inject: lock → preflight → worktree on run/<run_id> → (decoy) → onset delay → distractor and
fault components (commit or drift) → (decoy) → record.
clear: lock → keep final sha → reset the run branch to base and sync → restore snapshots →
delete created objects → wait for health → record.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from faults import paths, records
from faults.authors import pick_author, render_message
from faults.catalog import Catalog, load_catalog
from faults.families import family
from faults.families._common import Change
from faults.kube import restorable
from faults.manifests import ManifestTree
from faults.model import Component, Target, Variant
from faults.ops import pointer, set_path
from faults.platform import iso
from faults.records import InjectionRecord

RESTART_ANNOTATION = "kubectl.kubernetes.io/restartedAt"
HEALTH_TIMEOUT_S = 600
HEALTH_POLL_S = 15
RESTART_AFTER_S = 180  # clear: wait this long before restarting the fault's workloads once
DECOY_EXCLUDE = ("loadgenerator", "redis-cart")
GIT_DATE = "%Y-%m-%dT%H:%M:%S%z"
RUN_ID = re.compile(r"run-[0-9a-f]{12}")
BACKGROUND_COMMITS = (5, 15)
MIN_BACKGROUND_GAP_S = 180
SYNC_STAMP = "verdict/commit"


class InjectionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    role: str  # "fault" | "distractor"
    component: Component
    target: Target


def default_platform() -> Any:
    from faults.platform import DefaultPlatform

    return DefaultPlatform()


# ------------------------------------------------------------------------------------ inject


def inject(
    variant_id: str,
    run_id: str | None = None,
    *,
    platform: Any = None,
    catalog: Catalog | None = None,
    runs_dir: Path | None = None,
) -> InjectionRecord:
    platform = platform or default_platform()
    catalog = catalog or load_catalog()
    variant = catalog.variant(variant_id)
    rng: random.Random = platform.rng
    with platform.lock():
        _preflight(platform, runs_dir)
        run_id = run_id or platform.new_run_id()
        if not RUN_ID.fullmatch(run_id):
            raise InjectionError(f"run id must look like run-<12 hex>, got {run_id!r}")
        if records.record_path(run_id, runs_dir).exists():
            raise InjectionError(f"run {run_id} already exists; pick a new run id")
        started = time.monotonic()
        rec = _start_record(platform, variant, run_id, rng)
        records.save(rec, runs_dir)
        steps = _steps(variant, catalog, rng)
        rec = _snapshot_namespace(platform, rec, steps[0].target.namespace, runs_dir)
        rec = rec.evolve(
            chosen_targets=tuple(s.target.to_dict() for s in steps if s.role == "fault")
        )
        decoy = _decoy_when(variant, rng)
        slept = 0.0
        try:
            rec = _background_history(platform, rec, steps, rng)
            records.save(rec, runs_dir)
            if decoy == "before":
                rec = _decoy(platform, rec, steps, rng, runs_dir)
            for step in (s for s in steps if s.role == "distractor"):
                rec = _apply(platform, rec, step, rng, runs_dir)
            platform.sleep(rec.onset_delay_s)
            slept += rec.onset_delay_s
            for i, step in enumerate(_git_work_first(steps)):
                if decoy == "after" and step.component.method == "drift":
                    rec = _decoy(platform, rec, steps, rng, runs_dir)
                    decoy = None
                if i:
                    pause = rng.randint(*variant.stagger_s)
                    platform.sleep(pause)
                    slept += pause
                rec = _apply(platform, rec, step, rng, runs_dir)
            if decoy == "after":
                rec = _decoy(platform, rec, steps, rng, runs_dir)
        except Exception as exc:
            # Reload: `_apply` saved snapshots and created objects to disk before changing
            # anything, and `clear` needs all of them, not this frame's older copy.
            rec = records.load(run_id, runs_dir)
            rec = rec.evolve(state="dirty", warnings=rec.warnings + (f"inject failed: {exc}",))
            records.save(rec, runs_dir)
            platform.runlog(
                run_id, "apply_change", False, 0, "change failed; cluster needs clearing"
            )
            raise
        rec = rec.evolve(state="active", injected_at=iso(platform.now()))
        records.save(rec, runs_dir)
        # Work time only: the onset and stagger pauses would hint at the variant's shape.
        busy_ms = max(0, int((time.monotonic() - started - slept) * 1000))
        platform.runlog(run_id, "apply_change", True, busy_ms, "change applied to the cluster")
    return rec


def _preflight(platform: Any, runs_dir: Path | None) -> None:
    busy = records.active(runs_dir)
    if busy:
        raise InjectionError(f"run {busy[0].run_id} is still active; clear it first")
    if not platform.git.is_clean():
        raise InjectionError("git tree has uncommitted changes; commit or stash them first")
    if not platform.cluster_healthy():
        raise InjectionError("cluster is not healthy (make status failed)")


def _start_record(
    platform: Any, variant: Variant, run_id: str, rng: random.Random
) -> InjectionRecord:
    base = platform.git.head()
    branch = f"run/{run_id}"
    worktree = platform.repo / paths.WORKTREE_REL
    platform.git.prepare_worktree(worktree, branch, base)
    return InjectionRecord(
        run_id=run_id,
        variant_id=variant.id,
        family=variant.family,
        split=variant.split,
        method=variant.method,
        state="injecting",
        created_at=iso(platform.now()),
        base_sha=base,
        worktree=str(worktree),
        branch=branch,
        onset_delay_s=rng.randint(*variant.onset_delay_s),
    )


def _steps(variant: Variant, catalog: Catalog, rng: random.Random) -> list[Step]:
    steps: list[Step] = []
    if variant.distractor:
        for comp in catalog.variant(variant.distractor).components:
            steps += [Step("distractor", comp, t) for t in _targets(comp, rng)]
    for comp in variant.components:
        steps += [Step("fault", comp, t) for t in _targets(comp, rng)]
    return steps


def _git_work_first(steps: list[Step]) -> list[Step]:
    """Fault steps with every commit before every drift step (stable otherwise).

    `make sync` is a server-side apply with --force-conflicts, so any sync after an
    out-of-band patch would put Git's value back and silently erase the drift.
    """
    faults_ = [s for s in steps if s.role == "fault"]
    return sorted(faults_, key=lambda s: s.component.method == "drift")


def _targets(comp: Component, rng: random.Random) -> list[Target]:
    return [rng.choice(comp.targets)] if comp.choose_one else list(comp.targets)


def _decoy_when(variant: Variant, rng: random.Random) -> str | None:
    if variant.decoy_commit is False:
        return None
    if variant.decoy_commit is True:
        return rng.choice(("before", "after"))
    return str(variant.decoy_commit)


# ------------------------------------------------------------------------------------ apply


def _apply(
    platform: Any, rec: InjectionRecord, step: Step, rng: random.Random, runs_dir: Path | None
) -> InjectionRecord:
    mod = family(step.component.family)
    worktree = Path(rec.worktree)
    tree = ManifestTree(worktree / paths.MANIFESTS_REL)
    getdoc = tree.get if step.component.method == "commit" else platform.kube.get
    changes: list[Change] = mod.plan(step.component, step.target, getdoc)
    if not any(ch.ops or ch.new_object or ch.restart for ch in changes):
        raise InjectionError(f"{step.target.ref}: the change is a no-op against the current state")
    rec = _snapshot(platform, rec, changes, runs_dir)
    if step.component.method == "commit":
        rec = _apply_commit(platform, rec, step, changes, tree, rng)
    else:
        rec = _apply_drift(platform, rec, step, changes)
    records.save(rec, runs_dir)
    return rec


def _snapshot(
    platform: Any, rec: InjectionRecord, changes: list[Change], runs_dir: Path | None
) -> InjectionRecord:
    """Record the live state of every object we are about to touch, once, before touching it."""
    seen = {
        s["target"]["kind"] + "/" + s["target"]["namespace"] + "/" + s["target"]["name"]
        for s in rec.snapshots
    }
    new = []
    for ch in changes:
        for tgt in (ch.target, ch.restart):
            if tgt is None or tgt.ref in seen:
                continue
            seen.add(tgt.ref)
            new.append({"target": _plain_target(tgt), "object": platform.kube.get(tgt)})
    if not new:
        return rec
    rec = rec.evolve(snapshots=rec.snapshots + tuple(new))
    records.save(rec, runs_dir)
    return rec


def _snapshot_namespace(
    platform: Any, rec: InjectionRecord, namespace: str, runs_dir: Path | None
) -> InjectionRecord:
    """Snapshot every object of the kinds a run can change, not just the fault's targets: the
    agent or the baseline may patch others, and clear must reset ownership on all of them."""
    snaps = tuple(
        {
            "target": {"kind": o["kind"], "namespace": namespace, "name": o["metadata"]["name"]},
            "object": o,
        }
        for o in platform.kube.list_objects(namespace)
    )
    rec = rec.evolve(snapshots=rec.snapshots + snaps)
    records.save(rec, runs_dir)
    return rec


def _plain_target(t: Target) -> dict[str, str]:
    return {"kind": t.kind, "namespace": t.namespace, "name": t.name}


def _restart_ops(doc: dict[str, Any], ts: str) -> list[dict[str, Any]]:
    path = pointer("spec", "template", "metadata", "annotations", RESTART_ANNOTATION)
    return set_path(doc, path, ts)


def _apply_commit(
    platform: Any,
    rec: InjectionRecord,
    step: Step,
    changes: list[Change],
    tree: ManifestTree,
    rng: random.Random,
) -> InjectionRecord:
    created = []
    removals = _expected_removals(tree, changes)
    # Another session (or an agent's fix) may have patched these objects since the last clear;
    # make Git their sole owner first, or a removal in this commit would not land.
    for ch in changes:
        if platform.kube.get(ch.target) is not None:
            platform.kube.drop_foreign_owners(ch.target)
    for ch in changes:
        if ch.new_object is not None:
            tree.add_object(ch.new_object, near=ch.restart or step.target)
            created.append({"target": _plain_target(ch.target), "role": step.role})
        elif ch.ops:
            tree.apply_ops(ch.target, list(ch.ops))
        if ch.restart is not None and ch.target.kind != "ConfigMap":
            # ConfigMap changes need no restart in Git: sync stamps a config hash on the pod
            # template, which rolls the consumers. Other restarts are the GitOps-style
            # template stamp, in the format `kubectl rollout restart` writes.
            doc = tree.get(ch.restart)
            tree.apply_ops(ch.restart, _restart_ops(doc, _kubectl_time(platform.now())))
    lead = changes[0]
    sha, entry = _commit(platform, rec, lead.change_kind, lead.context, step.role, rng)
    _sync_and_confirm(platform, rec, sha, [ch.target for ch in changes])
    _confirm_removals(platform, removals)
    return rec.evolve(commits=rec.commits + (entry,), created=rec.created + tuple(created))


def _expected_removals(tree: ManifestTree, changes: list[Change]) -> list[tuple[Target, str, Any]]:
    """(target, parent path, removed item) for every `remove` op, read from Git before the edit."""
    from faults.ops import get

    out = []
    for ch in changes:
        doc = tree.get(ch.target) if ch.ops else None
        for op in ch.ops:
            if op["op"] == "remove" and doc is not None:
                parent, _, key = op["path"].rpartition("/")
                parent_value = get(doc, parent)
                item = parent_value[int(key)] if isinstance(parent_value, list) else key
                out.append((ch.target, parent, item))
    return out


def _confirm_removals(platform: Any, removals: list[tuple[Target, str, Any]]) -> None:
    """Server-side apply removes a field only if the sync manager owns it alone. If anything
    else co-owns it, the commit "lands" but the field stays: fail loudly instead of running
    a fault that isn't there."""
    from faults.ops import get

    for target, parent, item in removals:
        live_parent = get(platform.kube.get(target) or {}, parent)
        if isinstance(live_parent, list):
            name = item.get("name") if isinstance(item, dict) else None
            still = any(
                (name is not None and isinstance(x, dict) and x.get("name") == name) or x == item
                for x in live_parent
            )
        else:
            still = isinstance(live_parent, dict) and item in live_parent
        if still:
            raise InjectionError(
                f"{target.ref}: a field removed in Git is still live (shared field ownership; "
                "run `python -m faults reset-baseline`)"
            )


def _kubectl_time(ts: Any) -> str:
    return ts.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sync_and_confirm(platform: Any, rec: InjectionRecord, sha: str, targets: list[Target]) -> None:
    """Sync, then check the commit is live, so a failed apply never yields a fault-free run."""
    if not platform.sync(Path(rec.worktree)):
        detail = getattr(platform, "last_error", "")
        raise InjectionError(f"make sync failed; the change is not on the cluster. {detail}")
    for target in targets:
        live = platform.kube.get(target) or {}
        stamped = (live.get("metadata", {}).get("annotations") or {}).get(SYNC_STAMP)
        if stamped != sha:
            raise InjectionError(f"{target.ref} is not at the new commit after sync")


def _commit(
    platform: Any,
    rec: InjectionRecord,
    kind: str,
    context: dict[str, str],
    role: str,
    rng: random.Random,
    dates: tuple[Any, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    author = pick_author(rng)
    message = render_message(kind, context, rng)
    if dates is None:
        now = platform.now()
        authored = now - timedelta(minutes=rng.randint(2, 90), seconds=rng.randint(0, 59))
    else:
        authored, now = dates
    sha = platform.git.commit_all(
        Path(rec.worktree), message, author, authored.strftime(GIT_DATE), now.strftime(GIT_DATE)
    )
    return sha, {
        "sha": sha,
        "role": role,
        "author": author.ident,
        "message": message,
        "ts": iso(now),
    }


def _apply_drift(
    platform: Any, rec: InjectionRecord, step: Step, changes: list[Change]
) -> InjectionRecord:
    drift, created = [], []
    for ch in changes:
        if ch.new_object is not None:
            platform.kube.create(ch.new_object)
            created.append({"target": _plain_target(ch.target), "role": step.role})
            drift.append(
                {"role": step.role, "target": _plain_target(ch.target), "action": "create"}
            )
        elif ch.ops:
            platform.kube.patch_json(ch.target, list(ch.ops))
            drift.append(
                {
                    "role": step.role,
                    "target": _plain_target(ch.target),
                    "action": "patch",
                    "ops": list(ch.ops),
                }
            )
        if ch.restart is not None:
            platform.kube.rollout_restart(ch.restart)
            drift.append(
                {"role": step.role, "target": _plain_target(ch.restart), "action": "restart"}
            )
    return rec.evolve(drift=rec.drift + tuple(drift), created=rec.created + tuple(created))


def _decoy(
    platform: Any,
    rec: InjectionRecord,
    steps: list[Step],
    rng: random.Random,
    runs_dir: Path | None,
) -> InjectionRecord:
    """A harmless, realistic commit on a service the fault doesn't touch."""
    tree = ManifestTree(Path(rec.worktree) / paths.MANIFESTS_REL)
    touched = {s.target.name for s in steps}
    candidates = [
        Target("Deployment", s.target.namespace, n)
        for s in steps[:1]
        for n in _deployment_names(tree, s.target.namespace)
        if n not in touched and n not in DECOY_EXCLUDE
    ]
    if not candidates:
        return rec.evolve(warnings=rec.warnings + ("no decoy candidate",))
    target = rng.choice(candidates)
    kind = _harmless_change(tree, target, rng)
    sha, entry = _commit(platform, rec, kind, {"svc": target.name}, "decoy", rng)
    _sync_and_confirm(platform, rec, sha, [target])
    rec = rec.evolve(commits=rec.commits + (entry,))
    records.save(rec, runs_dir)
    return rec


COMMENTS = (
    "owned by the storefront team",
    "see runbook in the team wiki",
    "ports must match the Service definition",
    "keep requests in line with the capacity sheet",
    "probe timings tuned for cold starts",
)


def _harmless_change(tree: ManifestTree, target: Target, rng: random.Random) -> str:
    """Make a real but harmless edit to `target` and return its change kind."""
    kind = rng.choice(("decoy_comment", "decoy_cpu_request", "memory_up"))
    if kind == "decoy_cpu_request" and _nudge_cpu_request(tree, target, rng):
        return kind
    if kind == "memory_up" and _raise_memory_limit(tree, target, rng):
        return kind
    tree.add_comment(target, rng.choice(COMMENTS))
    return "decoy_comment"


def _quiet_change(tree: ManifestTree, target: Target, rng: random.Random) -> str:
    """A harmless edit that never changes a pod template, so it rolls nothing.

    Background history must not restart pods: a burst of rollouts right before the fault
    would itself be a tell (and costs RAM), and its ReplicaSets would all share one age.
    """
    doc = tree.get(target)
    current = doc.get("spec", {}).get("revisionHistoryLimit")
    if rng.random() < 0.4:
        new = rng.choice([n for n in (3, 5, 8, 10) if n != current])
        tree.apply_ops(target, set_path(doc, "/spec/revisionHistoryLimit", new))
        return "history_limit"
    tree.add_comment(target, rng.choice(COMMENTS))
    return "decoy_comment"


def _raise_memory_limit(tree: ManifestTree, target: Target, rng: random.Random) -> bool:
    from faults.families._common import resource_ops
    from faults.ops import parse_quantity

    doc = tree.get(target)
    res = doc["spec"]["template"]["spec"]["containers"][0].get("resources") or {}
    lim = (res.get("limits") or {}).get("memory")
    if not lim:
        return False
    new = int(parse_quantity(lim) / 2**20) + rng.choice((16, 32, 64))
    tree.apply_ops(target, resource_ops(doc, None, "memory", limit=f"{new}Mi"))
    return True


def _background_history(
    platform: Any, rec: InjectionRecord, steps: list[Step], rng: random.Random
) -> InjectionRecord:
    """5-15 harmless commits by the same authors and message pools as the fault, spread
    between the base commit and now, so author, recency and message style stop
    identifying the fault commit. One sync applies them all."""
    tree = ManifestTree(Path(rec.worktree) / paths.MANIFESTS_REL)
    ns = steps[0].target.namespace
    touched = {s.target.name for s in steps}
    names = [n for n in _deployment_names(tree, ns) if n not in DECOY_EXCLUDE and n not in touched]
    if not names:
        return rec
    now = platform.now()
    start = max(platform.git.commit_time(rec.base_sha), now - timedelta(days=7))
    end = now - timedelta(minutes=10)
    span = (end - start).total_seconds()
    # Never denser than one commit per few minutes: a burst right after a fresh base commit
    # would itself look staged. A very recent base simply gets fewer (or no) commits.
    wanted = getattr(platform, "background_commits", BACKGROUND_COMMITS)
    count = min(rng.randint(*wanted), int(span // MIN_BACKGROUND_GAP_S))
    if count <= 0:
        return rec
    times = sorted(start + timedelta(seconds=rng.uniform(0, span)) for _ in range(count))
    entries = []
    for when in times:
        target = Target("Deployment", ns, rng.choice(names))
        kind = _quiet_change(tree, target, rng)
        authored = when - timedelta(minutes=rng.randint(0, 120))
        _, entry = _commit(
            platform, rec, kind, {"svc": target.name}, "background", rng, (authored, when)
        )
        entries.append(entry)
    _sync_and_confirm(platform, rec, entries[-1]["sha"], [])
    return rec.evolve(commits=rec.commits + tuple(entries))


def _deployment_names(tree: ManifestTree, namespace: str) -> list[str]:
    # The tree also holds other namespaces (P1's monitoring stack); never pick those.
    return tree.names("Deployment", namespace)


def _nudge_cpu_request(tree: ManifestTree, target: Target, rng: random.Random) -> bool:
    from faults.families._common import resource_ops
    from faults.ops import parse_quantity

    doc = tree.get(target)
    res = doc["spec"]["template"]["spec"]["containers"][0].get("resources") or {}
    req, lim = (res.get("requests") or {}).get("cpu"), (res.get("limits") or {}).get("cpu")
    if not req or not lim:
        return False
    new = int(parse_quantity(req) * 1000) + rng.choice((10, 20, 25))
    if new > parse_quantity(lim) * 1000:
        return False
    tree.apply_ops(target, resource_ops(doc, None, "cpu", request=f"{new}m"))
    return True


# ------------------------------------------------------------------------------------ clear


def clear(
    run_id: str,
    *,
    platform: Any = None,
    runs_dir: Path | None = None,
    health_timeout_s: int = HEALTH_TIMEOUT_S,
) -> None:
    platform = platform or default_platform()
    with platform.lock():
        rec = records.load(run_id, runs_dir)
        if rec.state == "cleared":
            return
        started = time.monotonic()
        rec = rec.evolve(state="clearing")
        records.save(rec, runs_dir)
        worktree = Path(rec.worktree)
        # 1. Undo out-of-band state: snapshots back, created objects gone (sync never prunes).
        for snap in rec.snapshots:
            target = Target(**snap["target"])
            if snap["object"] is None:
                platform.kube.delete(target)
                continue
            live = platform.kube.get(target)
            if live is None or _state(live) != _state(snap["object"]):
                platform.kube.replace(restorable(snap["object"]))
            # replace (and any patch) co-owns fields; drop that so Git owns them alone again
            platform.kube.drop_foreign_owners(target)
        for obj in rec.created:
            platform.kube.delete(Target(**obj["target"]))
        # 2. Git last, so it wins on every field it owns and every object carries the base sha.
        if worktree.exists():
            head = platform.git.head(cwd=worktree)
            if rec.final_sha is None and head != rec.base_sha:  # a retry must not overwrite it
                platform.git.keep_ref(f"refs/verdict-runs/{run_id}", head)
                rec = rec.evolve(final_sha=head)
                records.save(rec, runs_dir)
            platform.git.reset_hard(worktree, rec.base_sha)
            if not platform.sync(worktree):
                rec = rec.evolve(state="dirty", warnings=rec.warnings + ("sync failed in clear",))
                records.save(rec, runs_dir)
                platform.runlog(run_id, "restore_baseline", False, 0, "baseline sync failed")
                detail = getattr(platform, "last_error", "")
                raise InjectionError(f"make sync failed while clearing; run is dirty. {detail}")
        first = min(RESTART_AFTER_S, health_timeout_s)
        healthy = _wait_healthy(platform, first)
        if not healthy:
            # A pod that started during the clear can read a ConfigMap value the kubelet hadn't
            # refreshed yet, and sync won't roll it again (the config hash is already back).
            # Restart the fault's workloads once (machine A, Dec 2: configmap_typo left
            # cartservice on the typo after a clean revert).
            restarted = _restart_targets(platform, rec)
            if restarted:
                rec = rec.evolve(warnings=rec.warnings + (f"restarted {', '.join(restarted)}",))
                records.save(rec, runs_dir)
            healthy = _wait_healthy(platform, max(0, health_timeout_s - first))
        rec = rec.evolve(state="cleared" if healthy else "dirty", cleared_at=iso(platform.now()))
        records.save(rec, runs_dir)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        platform.runlog(
            run_id,
            "restore_baseline",
            healthy,
            elapsed_ms,
            "cluster returned to baseline" if healthy else "cluster not healthy",
        )
        if not healthy:
            raise InjectionError(f"cluster not healthy {health_timeout_s}s after clearing")
        platform.git.remove_worktree(worktree, rec.branch)


def _state(obj: dict[str, Any]) -> Any:
    """What `replace` would change: everything but server-owned metadata and status."""
    return restorable(obj)


def reset_baseline(
    platform: Any = None, namespace: str = "boutique", health_timeout_s: int = HEALTH_TIMEOUT_S
) -> None:
    """Return field ownership in `namespace` to Git alone and re-sync HEAD.

    For a cluster that earlier clears left with shared ownership. P5 can also call it in its
    reset step. It changes no values Git sets; it refuses while a run is active.
    """
    platform = platform or default_platform()
    with platform.lock():
        busy = records.active()
        if busy:
            raise InjectionError(f"run {busy[0].run_id} is active; clear it first")
        for obj in platform.kube.list_objects(namespace):
            platform.kube.drop_foreign_owners(
                Target(obj["kind"], namespace, obj["metadata"]["name"])
            )
        if not platform.sync(platform.repo):
            raise InjectionError(f"make sync failed. {getattr(platform, 'last_error', '')}")
        if not _wait_healthy(platform, health_timeout_s):
            raise InjectionError("cluster not healthy after reset-baseline")


def _restart_targets(platform: Any, rec: Any) -> list[str]:
    """Roll each workload the fault chose (Deployments only). Returns their refs."""
    done = []
    for t in rec.chosen_targets or ():
        if t.get("kind") != "Deployment":
            continue
        target = Target(kind="Deployment", namespace=t["namespace"], name=t["name"])
        if platform.kube.get(target) is None:
            continue
        platform.kube.rollout_restart(target)
        # `rollout restart` leaves restartedAt owned by kubectl-rollout, which the next make
        # sync reports as drift and refuses (machine A, Dec 2). Hand the fields back to Git.
        platform.kube.drop_foreign_owners(target)
        done.append(target.ref)
    return done


def _wait_healthy(platform: Any, timeout_s: int) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        if platform.cluster_healthy():
            return True
        if time.monotonic() >= deadline:
            return False
        platform.sleep(HEALTH_POLL_S)
