"""Find one Kubernetes object in platform/manifests/boutique at a Git revision, as text.

Tier 0 patches are text edits of these files (so diffs stay minimal and reviewable), and
`git show <rev>:<path>` is the only way older versions are read (no checkout).
"""

from __future__ import annotations

import difflib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

MANIFEST_DIR = "platform/manifests/boutique"
_SEP = re.compile(r"^---\s*$")
_REV = re.compile(r"^(HEAD|[0-9a-f]{7,40})(\^)?$")


class ManifestError(RuntimeError):
    pass


@dataclass(frozen=True)
class ManifestDoc:
    path: str  # repo-relative
    file_text: str  # whole file at `rev`
    start: int  # first line of the document (index into file_text.splitlines(True))
    end: int  # one past its last line
    obj: dict[str, Any]
    rev: str

    @property
    def lines(self) -> list[str]:
        return self.file_text.splitlines(keepends=True)[self.start : self.end]


def _git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=30
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ManifestError(f"git {' '.join(args[:2])} failed") from exc


def read_file(repo: Path, path: str, rev: str = "HEAD") -> str:
    if not _REV.match(rev):
        raise ManifestError(f"refusing revision {rev!r}")
    return _git(repo, "show", f"{rev}:{path}")


def documents(text: str) -> list[tuple[int, int, dict[str, Any]]]:
    """(start, end, parsed) for each non-empty YAML document in a multi-document file."""
    lines = text.splitlines(keepends=True)
    bounds, start = [], 0
    for i, line in enumerate(lines):
        if _SEP.match(line):
            bounds.append((start, i))
            start = i + 1
    bounds.append((start, len(lines)))
    out = []
    for s, e in bounds:
        obj = yaml.safe_load("".join(lines[s:e]))
        if isinstance(obj, dict) and obj.get("kind"):
            out.append((s, e, obj))
    return out


def find_doc(repo: str | Path, kind: str, name: str, rev: str = "HEAD") -> ManifestDoc | None:
    repo = Path(repo)
    if not _REV.match(rev):
        raise ManifestError(f"refusing revision {rev!r}")
    listing = _git(repo, "ls-tree", "-r", "--name-only", rev, "--", MANIFEST_DIR)
    found = None
    for path in sorted(p for p in listing.splitlines() if p.endswith((".yaml", ".yml"))):
        text = read_file(repo, path, rev)
        for s, e, obj in documents(text):
            if obj.get("kind") == kind and (obj.get("metadata") or {}).get("name") == name:
                if found is not None:
                    raise ManifestError(f"{kind}/{name} is defined twice")
                found = ManifestDoc(path=path, file_text=text, start=s, end=e, obj=obj, rev=rev)
    return found


def resolve_commit(repo: str | Path, sha: str) -> str | None:
    """Full sha of `sha` if this repo has that commit, else None."""
    if not isinstance(sha, str) or not _REV.match(sha) or sha.startswith("HEAD"):
        return None
    try:
        return _git(Path(repo), "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}").strip()
    except ManifestError:
        return None


def is_ancestor(repo: str | Path, sha: str, base: str) -> bool:
    if not (_REV.match(sha) and _REV.match(base)):
        return False
    try:
        subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, base],
            check=True,
            capture_output=True,
            timeout=30,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    return True


def commit_files(repo: str | Path, sha: str) -> list[str]:
    """Files a commit changed, from Git itself (never trust a caller's list)."""
    if not _REV.match(sha):
        raise ManifestError(f"refusing revision {sha!r}")
    out = _git(Path(repo), "show", "--name-only", "--format=", "--no-renames", sha)
    return [line for line in out.splitlines() if line.strip()]


def replace_doc(doc: ManifestDoc, new_doc_lines: list[str]) -> str:
    """The whole file text with `doc`'s lines replaced."""
    lines = doc.file_text.splitlines(keepends=True)
    return "".join(lines[: doc.start] + new_doc_lines + lines[doc.end :])


def unified_diff(path: str, old_text: str, new_text: str) -> str:
    """A git-style unified diff of one in-place file edit (what verify applies)."""
    body = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )
    return f"diff --git a/{path} b/{path}\n{body}" if body else ""
