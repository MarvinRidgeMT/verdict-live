"""Tier 0 run: drift overlay -> diagnose -> fix -> limits -> Proposal, or step down.

Every fact used is a run-log line (evidence id) and the proposal's rationale cites them.
Any fact that doesn't hold, or any read that fails, steps down to Tier 1 instead of guessing.
No model is ever called here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent.runlog import RunLogger
from agent.tier0 import facts as F
from agent.tier0.conditions import ConditionError, evaluate
from agent.tier0.drift import detect, mismatched_field
from agent.tier0.fixes import FixError, oom_new_limit, set_memory_limit
from agent.tier0.live import DNS_LABEL, LiveError, LiveReader
from agent.tier0.manifests import (
    ManifestDoc,
    ManifestError,
    find_doc,
    replace_doc,
    resolve_commit,
    unified_diff,
)
from agent.tier0.playbook import Playbook, load_playbooks
from agent.tier0.prom import PromClient, PromError
from agent.tier0.quantity import QuantityError, to_bytes, to_mi_ceil
from agent.tier0.restore import (
    check_revert_confined,
    field_value,
    find_breaking_commit,
    restore_lines,
)
from agent.types import Proposal, RouteDecision, Tier0Result

COMPONENT = "tier0"


class StepDown(Exception):
    """Stop Tier 0 and hand the incident to Tier 1 with this reason."""


@dataclass
class _Ctx:
    book: Playbook
    target: dict[str, str]
    incident: Mapping[str, Any]
    config: Mapping[str, Any]
    run_log: RunLogger
    repo_root: Path
    prom: PromClient
    live: LiveReader
    ids: list[str] = field(default_factory=list)
    diag: dict[str, Any] = field(default_factory=dict)
    diag_ids: dict[str, str] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)

    def note(self, summary: str, **extra: Any) -> str:
        ev = self.run_log.log(
            component=COMPONENT,
            tier="0",
            ok=True,
            result_summary=summary[:300],
            args={"playbook": self.book.id, "target": self.target},
            extra={"playbook": self.book.id, **extra},
        )
        self.ids.append(ev)
        return ev


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _first_alert(incident: Mapping[str, Any]) -> datetime | None:
    starts = [
        _ts(a["starts_at"])
        for a in incident.get("alerts", [])
        if a.get("status") == "firing" and a.get("starts_at")
    ]
    return min(starts) if starts else None


def _first_alert_str(incident: Mapping[str, Any]) -> str | None:
    first = _first_alert(incident)
    return first.strftime("%Y-%m-%dT%H:%M:%SZ") if first else None


def _require_failing_probe_only(ctx: _Ctx, found: Any, container: str | None) -> None:
    """Restore only the probe the events say is failing, and only if it's all the commit changed."""
    good = field_value(found.good.obj, "probes", container)
    bad = field_value(found.bad.obj, "probes", container)
    changed = {k for k in good if good[k] != bad[k]}
    pods = {
        p["name"] for p in ctx.incident.get("pods", []) if F.workload_of(p) == ctx.target["name"]
    }
    failing = F.failing_probes(dict(ctx.incident), pods)
    if len(changed) != 1 or not changed <= failing:
        raise FixError(
            f"probe_not_confined: commit changed {sorted(changed)}, failing {sorted(failing)}"
        )


def _public_target(target: Mapping[str, str]) -> dict[str, str]:
    return {k: target[k] for k in ("kind", "name", "namespace")}


def _container(obj: Mapping[str, Any], name: str) -> dict[str, Any]:
    for c in obj.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
        if c.get("name") == name:
            return c
    raise StepDown("container_not_in_manifest")


# --- drift overlay -------------------------------------------------------------------------


def _mem_limit(part: Mapping[str, Any]) -> int | None:
    try:
        return to_bytes(str(((part.get("resources") or {}).get("limits") or {})["memory"]))
    except (KeyError, TypeError, QuantityError):
        return None


def _require_resync_helps(ctx: _Ctx, drift: Any) -> None:
    """Re-syncing must move the drifted field toward fixing *this* cause, not just anywhere."""
    cause = ctx.book.cause
    if cause == "memory_limit_too_low":
        live, head = _mem_limit(drift.live), _mem_limit(drift.head)
        if live is None or head is None or head <= live:
            raise StepDown("drift_not_the_cause: HEAD's memory limit is not higher than live")
    elif cause == "missing_env_var":
        var = ctx.facts.get("log.missing_env_var", "")
        live_names = {e.get("name") for e in drift.live.get("env") or []}
        head_names = {e.get("name") for e in drift.head.get("env") or []}
        if not var or var in live_names or var not in head_names:
            raise StepDown("drift_not_the_cause: HEAD doesn't restore the missing variable")


def _drift_overlay(ctx: _Ctx, head: ManifestDoc) -> Proposal | None:
    t = ctx.target
    try:
        live_obj, live_ev = ctx.live.get(t["kind"], t["name"], t["namespace"])
    except LiveError as exc:
        raise StepDown("live_unavailable") from exc
    ctx.ids.append(live_ev)
    drift = detect(live_obj, head.obj, t.get("container"), ctx.book.watch)
    if drift is None:
        mismatch = mismatched_field(live_obj, head.obj, t.get("container"), ctx.book.watch)
        if mismatch:
            # Live differs from what we'd patch, but nobody provably drifted it: a patch built
            # from Git could undo a newer live change (e.g. lower a raised limit).
            raise StepDown(f"live_differs_from_git:{mismatch}")
        return None
    ev = ctx.note(
        f"drift on {drift.field} by {drift.manager} at {drift.time}",
        drift_field=drift.field,
        manager=drift.manager,
        time=drift.time,
    )
    first = _first_alert(ctx.incident)
    slack = timedelta(seconds=float(ctx.config.get("tier0", {}).get("drift_slack_s", 1800)))
    window_start = _ts(ctx.incident["window"]["start"])
    try:
        when = _ts(drift.time)
    except ValueError as exc:
        raise StepDown("drift_time_unknown") from exc
    if first is None:
        raise StepDown("no_alert_start")  # can't tell drift-before from drift-during
    if when > first:
        raise StepDown("drift_during_incident")
    if when < window_start - slack:
        raise StepDown("stale_drift")  # live != Git from long before: not ours to explain
    if drift.field == "image":
        raise StepDown("image_drift_needs_admin")  # admission R2: agents can't edit images
    _require_resync_helps(ctx, drift)
    return Proposal(
        diff="",
        action="resync",
        cause_label=ctx.book.cause,
        target=_public_target(t),
        verify_contract=ctx.book.verify_contract["name"],
        evidence_ids=tuple(ctx.ids),
        rationale=(
            f"{ctx.book.id}: {t['kind']}/{t['name']} {drift.field} was changed out of band "
            f"by {drift.manager} at {drift.time}, before the first alert [{ev}] "
            f"(live read [{live_ev}]); re-sync this one object from Git HEAD."
        ),
    )


# --- diagnose ------------------------------------------------------------------------------


def _render(query: str, target: Mapping[str, str]) -> str:
    name, container = target["name"], target.get("container", "")
    if not DNS_LABEL.match(name) or (container and not DNS_LABEL.match(container)):
        raise StepDown("unsafe_name")
    pod_regex = f"{name}-[a-z0-9]+-[a-z0-9]{{5}}"
    return (
        query.replace("{{deployment}}", name)
        .replace("{{container}}", container)
        .replace("{{pod_regex}}", pod_regex)
    )


def _diagnose(ctx: _Ctx) -> None:
    for step in ctx.book.diagnose:
        if "promql" in step:
            name = step["save_as"]
            try:
                values, ev = ctx.prom.instant(_render(step["promql"], ctx.target))
            except PromError as exc:
                raise StepDown("diagnose_failed:prom_unreachable") from exc
            ctx.ids.append(ev)
            if values:
                ctx.diag[name] = max(values)
            elif "empty_as" in step:
                ctx.diag[name] = step["empty_as"]
            else:
                raise StepDown(f"diagnose_failed:{name}_no_data")
            ctx.diag_ids[name] = ev
        elif "require" in step:
            try:
                ok = evaluate(step["require"], ctx.diag)
            except ConditionError as exc:
                raise StepDown(f"diagnose_failed:{step['require']}") from exc
            if not ok:
                ctx.note(f"diagnose failed: {step['require']}", diag=ctx.diag)
                raise StepDown(f"diagnose_failed:{step['require']}")
        else:
            CHECKS[step["check"]](ctx)


# --- fixes ---------------------------------------------------------------------------------


def _limit_at(ctx: _Ctx, path: str, rev: str) -> int | None:
    try:
        doc = find_doc(ctx.repo_root, ctx.target["kind"], ctx.target["name"], rev=rev)
        if doc is None or doc.path != path:
            return None
        return to_bytes(
            _container(doc.obj, ctx.target["container"])["resources"]["limits"]["memory"]
        )
    except (ManifestError, StepDown, KeyError, TypeError, QuantityError, AttributeError):
        return None


def _prev_good_limit(ctx: _Ctx, head: ManifestDoc) -> tuple[int | None, str | None]:
    """The limit before the newest window commit that changed this container's limit.

    Walks commits newest first and skips ones that touched the file without changing the
    limit (e.g. background noise commits)."""
    commits = sorted(
        (c for c in ctx.incident.get("recent_commits", []) if head.path in c.get("files", [])),
        key=lambda c: c["ts"],
        reverse=True,
    )
    for c in commits:
        sha = c["sha"]
        at, before = _limit_at(ctx, head.path, sha), _limit_at(ctx, head.path, f"{sha}^")
        if at is not None and before is not None and at != before:
            return before, sha
    return None, None


def _fix_oom(ctx: _Ctx, head: ManifestDoc) -> Proposal:
    t = ctx.target
    c = _container(head.obj, t["container"])
    res = c.get("resources") or {}
    try:
        current = to_bytes(res["limits"]["memory"])
        request = to_bytes((res.get("requests") or {}).get("memory", "0"))
        ceiling = to_bytes(str(ctx.book.limits["ceiling"]))
    except (KeyError, TypeError, QuantityError) as exc:
        raise StepDown("no_memory_limit_in_manifest") from exc
    prev_good, prev_sha = _prev_good_limit(ctx, head)
    peak = float(ctx.diag.get("peak_bytes", 0) or 0)
    try:
        new = oom_new_limit(
            current=current, peak=peak, request=request, prev_good=prev_good, ceiling=ceiling
        )
        text = set_memory_limit(head, t["container"], to_mi_ceil(new))
    except FixError as exc:
        raise StepDown(f"fix_refused:{exc}") from exc
    diff = unified_diff(head.path, head.file_text, text)
    if not diff:
        raise StepDown("fix_is_a_no_op")
    values = {
        "current": res["limits"]["memory"],
        "request": (res.get("requests") or {}).get("memory"),
        "peak_bytes": peak,
        "prev_good": to_mi_ceil(prev_good) if prev_good else None,
        "prev_commit": prev_sha,
        "new": to_mi_ceil(new),
        "ceiling": ctx.book.limits["ceiling"],
    }
    fix_ev = ctx.note(f"limit {values['current']} -> {values['new']}", values=values)
    d = ctx.diag_ids
    rationale = (
        f"{ctx.book.id}: {t['name']}/{t['container']} was OOMKilled "
        f"{int(ctx.diag.get('oomkilled_in_window', 0))}x in the window "
        f"[{d.get('oomkilled_in_window', '')}] and restarted "
        f"{ctx.diag.get('restarts_delta_10m', 0):.0f}x in 10m [{d.get('restarts_delta_10m', '')}]; "
        f"peak working set {to_mi_ceil(peak)} [{d.get('peak_bytes', '')}]. Raise limits.memory "
        f"{values['current']} -> {values['new']} = min({values['ceiling']}, max(2 x current, "
        f"1.5 x peak, request {values['request']}, prev_good {values['prev_good']}))"
        + (f" (limit before commit {prev_sha[:12]})" if prev_sha else "")
        + f" [{fix_ev}]."
    )
    return Proposal(
        diff=diff,
        rationale=rationale,
        evidence_ids=tuple(ctx.ids),
        cause_label=ctx.book.cause,
        target=_public_target(t),
        verify_contract=ctx.book.verify_contract["name"],
        action="patch",
    )


# --- named live checks (read-only) ---------------------------------------------------------


def _check_env_absent(ctx: _Ctx) -> None:
    var = ctx.facts.get("log.missing_env_var", "")
    t = ctx.target
    try:
        obj, ev = ctx.live.get("Deployment", t["name"], t["namespace"])
    except LiveError as exc:
        raise StepDown("live_unavailable") from exc
    ctx.ids.append(ev)
    names = {
        e.get("name")
        for c in obj.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        if c.get("name") == t.get("container")
        for e in c.get("env") or []
    }
    if not var or var in names:
        raise StepDown("diagnose_failed:env_var_present_live")
    ctx.diag["missing_env_var"] = var
    ctx.diag_ids["missing_env_var"] = ctx.note(
        f"{var} is absent from the live container env", missing_env_var=var
    )


def _check_selector(ctx: _Ctx) -> None:
    t = ctx.target
    try:
        svc, ev1 = ctx.live.get("Service", t["name"], t["namespace"])
        dep, ev2 = ctx.live.get("Deployment", t["name"], t["namespace"])
    except LiveError as exc:
        raise StepDown("live_unavailable") from exc
    ctx.ids += [ev1, ev2]
    selector = svc.get("spec", {}).get("selector") or {}
    labels = dep.get("spec", {}).get("template", {}).get("metadata", {}).get("labels") or {}
    ready = int(dep.get("status", {}).get("readyReplicas") or 0)
    matches = all(labels.get(k) == v for k, v in selector.items())
    if ready < 1 or matches or not selector:
        raise StepDown("diagnose_failed:selector_matches_ready_pods")
    ctx.diag_ids["selector"] = ctx.note(
        f"selector {selector} matches none of the {ready} Ready pods (labels {labels})",
        selector=selector,
        pod_labels=labels,
        ready=ready,
    )


CHECKS = {"env_var_absent_live": _check_env_absent, "selector_mismatch_live": _check_selector}


def _env_only_var_differs(
    good: Mapping[str, Any], head: Mapping[str, Any], container: str | None, var: str
) -> None:
    """Restoring env may bring back `var` (or undo its rename); no other variable may change."""

    def by_name(obj: Mapping[str, Any]) -> dict[str, Any]:
        return {e.get("name"): e for e in field_value(obj, "env", container) or []}

    g, h = by_name(good), by_name(head)
    if var in h:
        raise FixError("env_not_confined: HEAD already has the variable")
    same = all(h.get(name) == entry for name, entry in g.items() if name != var)
    extra = [name for name in h if name not in g]
    renamed_ok = not extra or (len(extra) == 1 and {**h[extra[0]], "name": var} == g[var])
    if not same or not renamed_ok:
        raise FixError("env_not_confined: restoring env would change other variables")


def _fix_restore(ctx: _Ctx, head: ManifestDoc) -> Proposal:
    t, fld = ctx.target, ctx.book.fix_template["field"]
    container = t.get("container")
    try:
        found = find_breaking_commit(
            ctx.repo_root,
            list(ctx.incident.get("recent_commits", [])),
            head,
            fld,
            container,
            before=_first_alert_str(ctx.incident),
        )
        if fld == "probes":
            _require_failing_probe_only(ctx, found, container)
        if fld == "env":
            var = ctx.diag.get("missing_env_var") or ctx.facts.get("log.missing_env_var", "")
            good_names = {
                e.get("name") for e in field_value(found.good.obj, "env", container) or []
            }
            if var not in good_names:
                raise FixError("env_source_missing: the good commit doesn't have the variable")
            _env_only_var_differs(found.good.obj, head.obj, container, var)
        lines = restore_lines(head, found, fld, container)
    except FixError as exc:
        raise StepDown(f"fix_refused:{exc}") from exc
    diff = unified_diff(head.path, head.file_text, replace_doc(head, lines))
    if not diff:
        raise StepDown("fix_is_a_no_op")
    ev = ctx.note(
        f"restore {fld} of {t['kind']}/{t['name']} from {found.sha[:12]}^",
        field=fld,
        broken_by=found.sha,
    )
    cited = " ".join(f"[{i}]" for i in ctx.diag_ids.values())
    rationale = (
        f"{ctx.book.id}: commit {found.sha[:12]} changed {fld} of {t['kind']}/{t['name']}"
        f"{'/' + container if container else ''}; restore it from {found.sha[:12]}^, "
        f"the last known-good version (nothing else differs) [{ev}] {cited}".rstrip()
    )
    return Proposal(
        diff=diff,
        rationale=rationale,
        evidence_ids=tuple(ctx.ids),
        cause_label=ctx.book.cause,
        target=_public_target(t),
        verify_contract=ctx.book.verify_contract["name"],
        action="patch",
    )


def _fix_revert(ctx: _Ctx, head: ManifestDoc) -> Proposal:
    t, fld = ctx.target, ctx.book.fix_template["field"]
    commits = list(ctx.incident.get("recent_commits", []))
    try:
        found = find_breaking_commit(ctx.repo_root, commits, head, fld, t.get("container"))
        commit = next(c for c in commits if c["sha"] == found.sha)
        check_revert_confined(ctx.repo_root, commit, found, fld, t.get("container"))
    except FixError as exc:
        raise StepDown(f"fix_refused:{exc}") from exc
    ev = ctx.note(f"revert {found.sha[:12]} (changed only {fld})", revert_sha=found.sha)
    return Proposal(
        diff="",
        action="revert",
        revert_sha=found.sha,
        evidence_ids=tuple(ctx.ids),
        cause_label=ctx.book.cause,
        target=_public_target(t),
        verify_contract=ctx.book.verify_contract["name"],
        rationale=(
            f"{ctx.book.id}: commit {found.sha[:12]} changed only the {fld} of "
            f"{t['kind']}/{t['name']}/{t.get('container')}; agents can't edit "
            f"images (admission R2), so git revert it [{ev}]."
        ),
    )


FIXES = {
    "set_memory_limit": _fix_oom,
    "restore_field_from_commit": _fix_restore,
    "revert_commit": _fix_revert,
}


def _check_patch(diff: str, head: ManifestDoc) -> None:
    try:
        from verify.shadow.patchfile import PatchRejected, parse_patch
    except ImportError:  # verify not installed: our own diff builder already guarantees shape
        return
    try:
        paths = parse_patch(diff).paths
    except PatchRejected as exc:
        raise StepDown(f"patch_rejected:{exc.reason}") from exc
    if paths != (head.path,):
        raise StepDown("patch_outside_target")


# --- entry point ---------------------------------------------------------------------------


def run(
    decision: RouteDecision,
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    config: Mapping[str, Any],
    run_log: RunLogger,
    repo_root: Path,
    prom: PromClient | None = None,
    live: LiveReader | None = None,
    playbooks: Mapping[str, Playbook] | None = None,
) -> Tier0Result:
    if decision.learned is not None:  # opt-in learn from approval: replay, no playbook
        from agent.tier0.learned import replay  # noqa: PLC0415

        return replay(decision, incident, run_log=run_log, repo_root=Path(repo_root))
    books = playbooks if playbooks is not None else load_playbooks()
    book = books.get(decision.cause_label or "")
    if book is None or not decision.target:
        ev = run_log.log(
            component=COMPONENT,
            tier="0",
            ok=True,
            result_summary="step down: no playbook for this decision",
        )
        return Tier0Result(status="step_down", step_down_reason="no_playbook", evidence_ids=(ev,))
    tcfg = config.get("tier0", {}) or {}
    ctx = _Ctx(
        book=book,
        target=dict(decision.target),
        incident=incident,
        config=config,
        run_log=run_log,
        repo_root=Path(repo_root),
        prom=prom or PromClient(run_log, tcfg.get("prom_url")),
        live=live or LiveReader(run_log),
        ids=list(decision.evidence_ids),
    )
    for cand in F.candidates(dict(incident), dict(evidence)):
        if all(cand.target.get(k) == ctx.target.get(k) for k in ("kind", "name", "container")):
            ctx.facts = dict(cand.facts)
    try:
        # Build the fix against what the cluster runs (the run branch's commit), never against
        # whatever this checkout's HEAD happens to be.
        rev = resolve_commit(ctx.repo_root, (incident.get("cluster") or {}).get("manifests_head"))
        if rev is None:
            raise StepDown("manifests_head_unknown")
        head = find_doc(ctx.repo_root, ctx.target["kind"], ctx.target["name"], rev=rev)
        if head is None:
            raise StepDown("manifest_not_found")
        proposal = _drift_overlay(ctx, head)
        if proposal is None:
            _diagnose(ctx)
            fix = FIXES.get(book.fix_template["kind"])
            if fix is None:
                raise StepDown(f"fix_not_built:{book.fix_template['kind']}")
            proposal = fix(ctx, head)
            if proposal.action == "patch":
                _check_patch(proposal.diff, head)
    except Exception as exc:  # noqa: BLE001 - any failure in Tier 0 means Tier 1, never a crash
        if isinstance(exc, StepDown):
            reason = str(exc)
        elif isinstance(exc, ManifestError):
            reason = "manifest_error"
        else:
            reason = f"internal_error:{type(exc).__name__}"
        ev = run_log.log(
            component=COMPONENT,
            tier="0",
            ok=True,
            result_summary=f"step down: {reason}"[:300],
            args={"playbook": book.id, "target": ctx.target},
            extra={"playbook": book.id, "step_down": reason, "diag": ctx.diag},
        )
        return Tier0Result(status="step_down", step_down_reason=reason, evidence_ids=(*ctx.ids, ev))
    ev = run_log.log(
        component=COMPONENT,
        tier="0",
        ok=True,
        result_summary=f"proposal: {proposal.action} {proposal.target['kind']}/"
        f"{proposal.target['name']} ({book.id})",
        args={"playbook": book.id, "target": ctx.target},
        extra={
            "playbook": book.id,
            "action": proposal.action,
            "verify_contract": proposal.verify_contract,
        },
    )
    ids = (*proposal.evidence_ids, ev)
    final = Proposal(
        diff=proposal.diff,
        rationale=proposal.rationale,
        evidence_ids=ids,
        cause_label=proposal.cause_label,
        target=proposal.target,
        verify_contract=proposal.verify_contract,
        revert_sha=proposal.revert_sha,
        action=proposal.action,
    )
    return Tier0Result(status="proposal", proposal=final, evidence_ids=ids)
