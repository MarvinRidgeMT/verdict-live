"""Does the cause's fault live in Git? If so, find the one window commit to revert. In code.

A fault injected by commit is on the run branch the cluster deploys (`cluster.manifests_head`),
not in the agent's own checkout. Compared with that checkout, live looks drifted, and a
`resync` re-applies the deployed (faulty) commit: nothing changes and verify fails (README,
"Honest limits"). So Tier 1 compares live with the *deployed* manifest first:
- live differs from the deployed manifest in the cause's fields -> drift, `resync` fixes it;
- live matches it, and one window commit put the faulty value there -> `revert` that commit;
- live matches it and no single confined commit explains it -> a person decides (never a
  no-op resync).

Safety rules for a revert (each failure -> `GitFaultError`, the reason goes to the run log):
- exactly one window commit, in the deployed history, changed the cause's fields of this object;
- it changed one file, only this object in it, and only the cause's fields of the object;
- it landed before the first alert (a later change may be someone's fix in progress);
- the deployed object still carries what that commit wrote in the cause's fields.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent.tier0.manifests import (
    ManifestDoc,
    ManifestError,
    commit_files,
    documents,
    find_doc,
    is_ancestor,
    read_file,
    resolve_commit,
)
from agent.tier1.drift import CAUSE_FIELDS, IGNORED, _under, declared_diff


class GitFaultError(Exception):
    """No safe revert: the reason, for the run log and the person who decides."""


@dataclass(frozen=True)
class Revert:
    sha: str
    path: str  # the one manifest file the commit changed
    paths: tuple[str, ...]  # dotted fields the revert restores


def deployed_doc(repo: Path, incident: Mapping[str, Any], kind: str, name: str) -> ManifestDoc:
    """The target's manifest at `cluster.manifests_head`, the commit the cluster runs."""
    head = (incident.get("cluster") or {}).get("manifests_head")
    rev = resolve_commit(repo, head) if isinstance(head, str) else None
    if rev is None:
        raise GitFaultError("manifests_head_unknown")
    try:
        doc = find_doc(repo, kind, name, rev=rev)
    except ManifestError as exc:
        raise GitFaultError(f"deployed_manifest_unreadable: {exc}") from exc
    if doc is None:
        raise GitFaultError(f"{kind}/{name} is not in the deployed manifests")
    return doc


def changed_paths(a: Any, b: Any) -> list[tuple[str, ...]]:
    """Every path where two manifest objects differ (either side may add a key)."""
    seen = {*declared_diff(a, b), *declared_diff(b, a)}
    return sorted(p for p in seen if not any(seg in IGNORED for seg in p))


def _cause_paths(paths: list[tuple[str, ...]], cause_label: str) -> list[tuple[str, ...]]:
    prefixes = CAUSE_FIELDS.get(cause_label, ())
    return [p for p in paths if any(_under(p, pre) for pre in prefixes)]


def _ts(value: Any) -> datetime | None:
    try:
        out = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=UTC)


def _first_alert(incident: Mapping[str, Any]) -> datetime | None:
    starts = [
        _ts(a.get("starts_at"))
        for a in incident.get("alerts") or []
        if a.get("status") == "firing" and a.get("starts_at")
    ]
    return min((s for s in starts if s is not None), default=None)


def _other_objects(repo: Path, path: str, rev: str, kind: str, name: str) -> list[Any]:
    return [
        o
        for _, _, o in documents(read_file(repo, path, rev))
        if (o.get("kind"), (o.get("metadata") or {}).get("name")) != (kind, name)
    ]


def find_revert(
    repo: Path, incident: Mapping[str, Any], head: ManifestDoc, cause_label: str
) -> Revert:
    """The single window commit whose revert undoes the cause's fault and nothing else."""
    if cause_label not in CAUSE_FIELDS:
        raise GitFaultError(f"no field map for cause {cause_label}")
    kind, name = head.obj["kind"], head.obj["metadata"]["name"]
    changers: list[tuple[Mapping[str, Any], ManifestDoc, ManifestDoc]] = []
    for c in incident.get("recent_commits") or []:
        sha = resolve_commit(repo, str(c.get("sha", "")))
        if sha is None or not is_ancestor(repo, sha, head.rev):
            continue  # not a commit the cluster runs
        try:
            if head.path not in commit_files(repo, sha):  # Git's list, not the incident's
                continue
            bad = find_doc(repo, kind, name, rev=sha)
            good = find_doc(repo, kind, name, rev=f"{sha}^")
        except ManifestError:
            continue
        if bad is None or good is None:
            continue
        if _cause_paths(changed_paths(good.obj, bad.obj), cause_label):
            changers.append(({**c, "sha": sha}, good, bad))
    if not changers:
        raise GitFaultError(f"no window commit changed the {cause_label} fields of {kind}/{name}")
    if len(changers) > 1:
        raise GitFaultError(f"multiple_commits: {len(changers)} window commits changed them")
    commit, good, bad = changers[0]
    sha = commit["sha"]
    first_alert = _first_alert(incident)
    landed = _ts(commit.get("ts"))
    if first_alert is not None and (landed is None or landed > first_alert):
        raise GitFaultError("changed_after_alert: possibly someone's fix in progress")
    if commit_files(repo, sha) != [head.path] or bad.path != head.path or good.path != head.path:
        raise GitFaultError("revert_not_confined: the commit touched other files")
    if _other_objects(repo, head.path, f"{sha}^", kind, name) != _other_objects(
        repo, head.path, sha, kind, name
    ):
        raise GitFaultError("revert_not_confined: the commit changed other objects in the file")
    changed = changed_paths(good.obj, bad.obj)
    outside = [p for p in changed if p not in _cause_paths(changed, cause_label)]
    if outside:
        also = ", ".join(".".join(p) for p in outside[:5])
        raise GitFaultError(f"revert_not_confined: the commit also changed {also}")
    if _cause_paths(changed_paths(bad.obj, head.obj), cause_label):
        raise GitFaultError("the fields changed again after the commit")
    return Revert(sha=sha, path=head.path, paths=tuple(".".join(p) for p in changed))
