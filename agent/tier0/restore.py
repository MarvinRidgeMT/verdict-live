"""Restore a field from the last known-good commit, or revert the commit that broke it.

Both look through the incident's window commits (newest first) for the one that changed the
watched field of this object. Safety rules (each failure -> FixError -> Tier 1):
- HEAD must still carry the broken value (nothing changed the field since);
- restore: the good document differs from HEAD's *only* in that field, so replacing the
  document can't drag other changes back with it;
- revert: the commit changed nothing but that field of that object (one file, one document).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.tier0.fixes import FixError
from agent.tier0.manifests import (
    ManifestDoc,
    ManifestError,
    commit_files,
    documents,
    find_doc,
    is_ancestor,
    read_file,
)

PROBES = ("livenessProbe", "readinessProbe", "startupProbe")


@dataclass(frozen=True)
class Found:
    sha: str
    good: ManifestDoc  # the object at sha^
    bad: ManifestDoc  # the object at sha


def _container(obj: Mapping[str, Any], name: str | None) -> dict[str, Any]:
    for c in obj.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
        if c.get("name") == name:
            return c
    raise FixError(
        f"container {name!r} not in {obj.get('kind')}/{obj.get('metadata', {}).get('name')}"
    )


def field_value(obj: Mapping[str, Any], field: str, container: str | None) -> Any:
    if field == "selector":
        return copy.deepcopy(obj.get("spec", {}).get("selector"))
    c = _container(obj, container)
    if field == "probes":
        return {p: copy.deepcopy(c.get(p)) for p in PROBES}
    return copy.deepcopy(c.get(field))


def without_field(obj: Mapping[str, Any], field: str, container: str | None) -> dict[str, Any]:
    out = copy.deepcopy(dict(obj))
    if field == "selector":
        out.get("spec", {}).pop("selector", None)
        return out
    c = _container(out, container)
    for key in PROBES if field == "probes" else (field,):
        c.pop(key, None)
    return out


def find_breaking_commit(
    repo: Path,
    commits: list[Mapping[str, Any]],
    head: ManifestDoc,
    field: str,
    container: str | None,
    before: str | None = None,
) -> Found:
    """The single window commit that changed `field` of this object. More than one -> refuse:
    the parent of the newest may still be broken, and of the oldest may undo a later fix."""
    kind, name = head.obj["kind"], head.obj["metadata"]["name"]
    changers = []
    for c in commits:
        try:
            if head.path not in commit_files(repo, c["sha"]):  # Git, not the incident's list
                continue
            if not is_ancestor(repo, c["sha"], head.rev):
                continue  # not in what the cluster runs
            bad = find_doc(repo, kind, name, rev=c["sha"])
            good = find_doc(repo, kind, name, rev=f"{c['sha']}^")
        except ManifestError:
            continue
        if bad is None or good is None or bad.path != head.path or good.path != head.path:
            continue
        if field_value(bad.obj, field, container) != field_value(good.obj, field, container):
            if before is not None and str(c.get("ts", "")) > before:
                # Changed after the alert: likely someone's fix in progress. Never undo it.
                raise FixError("field_changed_after_alert")
            changers.append(Found(sha=c["sha"], good=good, bad=bad))
    if not changers:
        raise FixError(f"no window commit changed {field}")
    if len(changers) > 1:
        raise FixError(f"multiple_field_changes: {len(changers)} window commits changed {field}")
    found = changers[0]
    if field_value(head.obj, field, container) != field_value(found.bad.obj, field, container):
        raise FixError("the field changed again after the breaking commit")
    return found


def restore_lines(head: ManifestDoc, found: Found, field: str, container: str | None) -> list[str]:
    """The good document's lines, if swapping it in changes only `field`."""
    if without_field(found.good.obj, field, container) != without_field(head.obj, field, container):
        raise FixError("restore_not_confined: the object changed elsewhere since the good commit")
    return found.good.lines


def check_revert_confined(
    repo: Path, commit: Mapping[str, Any], found: Found, field: str, container: str | None
) -> None:
    if commit_files(repo, found.sha) != [found.bad.path]:
        raise FixError("revert_not_confined: the commit touched other files")
    if without_field(found.good.obj, field, container) != without_field(
        found.bad.obj, field, container
    ):
        raise FixError("revert_not_confined: the commit changed other fields of the object")
    try:
        before = documents(read_file(repo, found.bad.path, f"{found.sha}^"))
        after = documents(read_file(repo, found.bad.path, found.sha))
    except ManifestError as exc:
        raise FixError("revert_not_confined: can't read the commit") from exc
    same_name = (found.bad.obj["kind"], found.bad.obj["metadata"]["name"])

    def rest(docs):
        return [
            o for _, _, o in docs if (o.get("kind"), o.get("metadata", {}).get("name")) != same_name
        ]

    if rest(before) != rest(after):
        raise FixError("revert_not_confined: the commit changed other objects in the file")
