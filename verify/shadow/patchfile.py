"""Validate an agent-authored unified diff before anything applies it.

The diff is untrusted model output, and the fix-test copy runs it before a human has
approved it, so this module is deliberately strict: only in-place edits of existing YAML
files under `platform/manifests/`, no structural changes (new, deleted, renamed, copied or
re-moded files), no binary hunks, no path tricks.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

MAX_PATCH_BYTES = 256 * 1024
MANIFESTS_PREFIX = "platform/manifests/"
YAML_SUFFIXES = (".yaml", ".yml")

_DIFF_GIT = re.compile(r"^diff --git a/(\S+) b/(\S+)$")
_STRUCTURAL = (
    ("new file mode", "creates a new file"),
    ("deleted file mode", "deletes a file"),
    ("rename from", "renames a file"),
    ("rename to", "renames a file"),
    ("copy from", "copies a file"),
    ("copy to", "copies a file"),
    ("old mode", "changes a file mode"),
    ("new mode", "changes a file mode"),
    ("similarity index", "renames or copies a file"),
)


class PatchRejected(ValueError):
    """The patch can't be tested on a copy; `reason` says why in plain words."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ParsedPatch:
    paths: tuple[str, ...]


def _strip_prefix(raw: str, prefix: str) -> str:
    path = raw.split("\t", 1)[0].strip()
    if path == "/dev/null":
        return path
    if not path.startswith(prefix):
        raise PatchRejected(f"path {path!r} has no {prefix!r} prefix")
    return path[len(prefix) :]


def _check_path(path: str) -> str:
    if "\x00" in path or "\\" in path or not path:
        raise PatchRejected(f"path {path!r} contains forbidden characters")
    if path.startswith("/") or ".." in path.split("/"):
        raise PatchRejected(f"path {path!r} escapes the manifests directory")
    if posixpath.normpath(path) != path:
        raise PatchRejected(f"path {path!r} is not normalized")
    if not path.startswith(MANIFESTS_PREFIX):
        raise PatchRejected(f"path {path!r} is outside {MANIFESTS_PREFIX}")
    if not path.endswith(YAML_SUFFIXES):
        raise PatchRejected(f"path {path!r} is not a YAML manifest")
    return path


def _check_pair(old: str, new: str) -> str:
    if old == "/dev/null":
        raise PatchRejected(f"the patch creates {new!r}; copies only test edits")
    if new == "/dev/null":
        raise PatchRejected(f"the patch deletes {old!r}; copies only test edits")
    if old != new:
        raise PatchRejected(f"the patch renames {old!r} to {new!r}")
    return _check_path(new)


def parse_patch(text: str) -> ParsedPatch:
    """Return the files a patch edits, or raise PatchRejected with a clear reason."""
    if len(text.encode("utf-8")) > MAX_PATCH_BYTES:
        raise PatchRejected(f"the patch is too large (limit {MAX_PATCH_BYTES} bytes)")
    if not text.strip():
        raise PatchRejected("the patch is empty")

    paths: list[str] = []
    old_path: str | None = None
    for line in text.splitlines():
        git_header = _DIFF_GIT.match(line)
        if git_header:
            _check_pair(git_header.group(1), git_header.group(2))
            continue
        if line.startswith("GIT binary patch") or line.startswith("Binary files "):
            raise PatchRejected("the patch contains a binary change")
        for marker, what in _STRUCTURAL:
            if line.startswith(marker):
                raise PatchRejected(f"the patch {what}; copies only test edits")
        if line.startswith("--- "):
            old_path = _strip_prefix(line[4:], "a/")
        elif line.startswith("+++ ") and old_path is not None:
            new_path = _strip_prefix(line[4:], "b/")
            path = _check_pair(old_path, new_path)
            if path not in paths:
                paths.append(path)
            old_path = None

    if not paths:
        raise PatchRejected("the patch names no file to change")
    return ParsedPatch(paths=tuple(paths))
