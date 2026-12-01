"""Git side of verify: render platform/manifests at a ref, find an incident's commits,
commit and revert fixes. Commits always carry a `Verdict-Incident: <id>` trailer, which
is how undo knows a commit belongs to the incident it was asked to undo.
"""

from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from verify.config import INCIDENT_TRAILER

MANIFESTS_DIR = "platform/manifests"
GIT_TIMEOUT_S = 60


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, stdin: str | None = None, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def current_branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()


def is_clean(repo: Path, path: str = MANIFESTS_DIR) -> bool:
    return git(repo, "status", "--porcelain", "--", path).strip() == ""


def resolve_commit(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def is_ancestor(repo: Path, commit: str, of: str = "HEAD") -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, of],
        capture_output=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )
    return proc.returncode == 0


def trailer_value(message: str, key: str = INCIDENT_TRAILER) -> list[str]:
    prefix = f"{key}:"
    return [line[len(prefix) :].strip() for line in message.splitlines() if line.startswith(prefix)]


def message_of(repo: Path, commit: str) -> str:
    return git(repo, "log", "-1", "--format=%B", commit)


def belongs_to_incident(repo: Path, commit: str, incident_id: str) -> bool:
    return incident_id in trailer_value(message_of(repo, commit))


def commits_for_incident(repo: Path, incident_id: str, ref: str = "HEAD") -> list[str]:
    """Commits reachable from `ref` whose trailer names `incident_id` (newest first)."""
    out = git(repo, "log", "--format=%H%x00%B%x1e", ref)
    found = []
    for record in out.split("\x1e"):
        if "\x00" not in record:
            continue
        sha, body = record.strip("\n").split("\x00", 1)
        if incident_id in trailer_value(body):
            found.append(sha.strip())
    return found


def find_revert(repo: Path, commit: str, ref: str = "HEAD") -> str | None:
    out = git(repo, "log", "--format=%H", f"--grep=This reverts commit {commit}", "-F", ref)
    shas = [line for line in out.splitlines() if line.strip()]
    return shas[0] if shas else None


def files_changed(repo: Path, commit: str) -> list[str]:
    out = git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit)
    return [line for line in out.splitlines() if line]


def commit_all(repo: Path, message: str, incident_id: str, path: str = MANIFESTS_DIR) -> str:
    git(repo, "add", "-A", "--", path)
    git(repo, "commit", "-q", "-F", "-", stdin=f"{message}\n\n{INCIDENT_TRAILER}: {incident_id}\n")
    return head(repo)


def revert(repo: Path, commit: str, incident_id: str) -> str:
    subject = git(repo, "log", "-1", "--format=%s", commit).strip()
    try:
        git(repo, "revert", "--no-commit", commit)
    except GitError:
        git(repo, "revert", "--abort", check=False)
        raise
    body = (
        f'Revert "{subject}"\n\nThis reverts commit {commit}.\n\n'
        f"{INCIDENT_TRAILER}: {incident_id}\n"
    )
    git(repo, "commit", "-q", "-F", "-", stdin=body)
    return head(repo)


# --- rendering ---------------------------------------------------------------------------

ObjKey = tuple[str, str, str]  # (kind, namespace, name)


@dataclass(frozen=True)
class Rendered:
    ref: str
    objects: dict[ObjKey, dict[str, Any]]


def _kustomize(directory: Path) -> str:
    proc = subprocess.run(
        ["kubectl", "kustomize", str(directory)],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0:
        raise GitError(f"kustomize build failed: {proc.stderr.strip()}")
    return proc.stdout


def parse_objects(text: str) -> dict[ObjKey, dict[str, Any]]:
    objects: dict[ObjKey, dict[str, Any]] = {}
    for doc in yaml.safe_load_all(text):
        if not isinstance(doc, dict) or "kind" not in doc:
            continue
        meta = doc.get("metadata", {})
        objects[(doc["kind"], meta.get("namespace", ""), meta["name"])] = doc
    return objects


def render(repo: Path, ref: str | None = "HEAD", subdir: str = MANIFESTS_DIR) -> Rendered:
    """kustomize build of platform/manifests at `ref` (None = the working tree)."""
    if ref is None:
        return Rendered("WORKTREE", parse_objects(_kustomize(repo / subdir)))
    sha = resolve_commit(repo, ref)
    archive = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", sha, subdir],
        capture_output=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )
    if archive.returncode != 0:
        raise GitError(f"git archive {sha} {subdir}: {archive.stderr.decode().strip()}")
    with tempfile.TemporaryDirectory(prefix="verify-render-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(tmp, filter="data")
        return Rendered(sha, parse_objects(_kustomize(Path(tmp) / subdir)))
