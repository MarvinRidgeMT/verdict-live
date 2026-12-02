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
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0] if args else ''} timed out after {GIT_TIMEOUT_S}s") from exc
    except OSError as exc:
        raise GitError(f"could not run git: {exc.strerror}") from exc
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
    """Values of `key:` in the trailer block (the last paragraph) only, so a mention in
    the body can't pose as a trailer."""
    paragraphs = [p for p in message.strip().split("\n\n") if p.strip()]
    if len(paragraphs) < 2:
        return []
    prefix = f"{key}:"
    return [
        line[len(prefix) :].strip()
        for line in paragraphs[-1].splitlines()
        if line.startswith(prefix)
    ]


def check_message(message: str) -> str:
    """A caller-supplied commit subject: one line, no trailer of ours."""
    if "\n" in message or "\r" in message:
        raise ValueError("commit message must be a single line (the subject)")
    if INCIDENT_TRAILER.lower() in message.lower():
        raise ValueError(f"commit message may not contain {INCIDENT_TRAILER}")
    if not message.strip():
        raise ValueError("commit message is empty")
    return message.strip()


def message_of(repo: Path, commit: str) -> str:
    return git(repo, "log", "-1", "--format=%B", commit)


def belongs_to_incident(repo: Path, commit: str, incident_id: str) -> bool:
    """Exactly one incident trailer, and it names `incident_id`."""
    return trailer_value(message_of(repo, commit)) == [incident_id]


def commits_for_incident(repo: Path, incident_id: str, ref: str = "HEAD") -> list[str]:
    """Commits reachable from `ref` whose trailer names `incident_id` (newest first)."""
    out = git(repo, "log", "--format=%H%x00%B%x1e", ref)
    found = []
    for record in out.split("\x1e"):
        if "\x00" not in record:
            continue
        sha, body = record.strip("\n").split("\x00", 1)
        if trailer_value(body) == [incident_id]:
            found.append(sha.strip())
    return found


def _patch_text(repo: Path, a: str, b: str) -> str:
    out = git(repo, "diff", "--no-color", "--no-ext-diff", a, b, "--", MANIFESTS_DIR)
    return "\n".join(line for line in out.splitlines() if not line.startswith("index "))


def find_revert(repo: Path, commit: str, incident_id: str, ref: str = "HEAD") -> str | None:
    """A commit after `commit` that carries this incident's trailer, says it reverts
    `commit`, and really is its inverse (its diff equals `commit`'s diff reversed). A
    message that only mentions the sha doesn't count."""
    out = git(
        repo, "log", "--format=%H", f"--grep=This reverts commit {commit}", "-F", f"{commit}..{ref}"
    )
    inverse = _patch_text(repo, commit, f"{commit}^")
    for sha in (line.strip() for line in out.splitlines() if line.strip()):
        if (
            belongs_to_incident(repo, sha, incident_id)
            and _patch_text(repo, f"{sha}^", sha) == inverse
        ):
            return sha
    return None


def files_changed(repo: Path, commit: str) -> list[str]:
    out = git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit)
    return [line for line in out.splitlines() if line]


def commit_files(repo: Path, message: str, incident_id: str, files: list[str]) -> str:
    """Commit exactly `files` (nothing else that happens to be in the tree)."""
    if not files:
        raise ValueError("nothing to commit")
    subject = check_message(message)
    git(repo, "add", "--", *files)
    body = f"{subject}\n\n{INCIDENT_TRAILER}: {incident_id}\n"
    git(repo, "commit", "-q", "-F", "-", "--", *files, stdin=body)
    return head(repo)


def commit_all(repo: Path, message: str, incident_id: str, path: str = MANIFESTS_DIR) -> str:
    """Commit every change under `path` (tests and tooling; apply-and-check uses
    commit_files with the patch's own files)."""
    git(repo, "add", "-A", "--", path)
    changed = git(repo, "diff", "--cached", "--name-only", "--", path).split()
    return commit_files(repo, message, incident_id, changed)


def revert(repo: Path, commit: str, incident_id: str) -> str:
    subject = git(repo, "log", "-1", "--format=%s", commit).strip()
    body = (
        f'Revert "{subject}"\n\nThis reverts commit {commit}.\n\n'
        f"{INCIDENT_TRAILER}: {incident_id}\n"
    )
    try:
        git(repo, "revert", "--no-commit", commit)
        git(repo, "commit", "-q", "-F", "-", stdin=body)
    except BaseException:
        # A failed or interrupted commit (hook, disk, identity, Ctrl-C) leaves the revert
        # staged; abort it so the repo is exactly as before and a retry starts clean.
        git(repo, "revert", "--abort", check=False)
        raise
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
    """kustomize output -> objects, after the same transforms `make sync` applies (the
    ConfigMap hash annotation; see verify/sync_compat.py)."""
    from verify.sync_compat import sync_transform

    docs = [d for d in yaml.safe_load_all(text) if isinstance(d, dict) and "kind" in d]
    objects: dict[ObjKey, dict[str, Any]] = {}
    for doc in sync_transform(docs):
        meta = doc.get("metadata", {})
        objects[(doc["kind"], meta.get("namespace", ""), meta["name"])] = doc
    return objects


def build(directory: Path) -> dict[ObjKey, dict[str, Any]]:
    """Objects `make sync` would apply from a platform/manifests directory."""
    return parse_objects(_kustomize(directory))


def render(repo: Path, ref: str | None = "HEAD", subdir: str = MANIFESTS_DIR) -> Rendered:
    """kustomize build of platform/manifests at `ref` (None = the working tree)."""
    if ref is None:
        return Rendered("WORKTREE", build(repo / subdir))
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
        return Rendered(sha, build(Path(tmp) / subdir))
