#!/usr/bin/env python3
"""Run the repo guards (guardlib.py). Exit 0 clean, 1 findings, 2 usage/git error.

  check.py files [--ignore GUARD]... PATH...
        pre-commit: the staged files (pre-commit has stashed unstaged edits).
        Reveal = marker file present AND VERDICT_REVEAL_HELDOUT=1.
  check.py tree
        every tracked file in the working tree (what `make ci` checks first).
  check.py history [REV | --all]
        every file version added or changed by any commit reachable from REV (default HEAD;
        --all = every local ref, used before the repo goes public).
        CI runs this: the repo goes public, so history counts. Reveal = that commit's tree has
        the marker file; the reveal date is checked against the commit date. Hashes from every
        version of faults/heldout.sha256 stay blocked.

Symlinks are checked by target. VERDICT_GUARD_TODAY=YYYY-MM-DD overrides today's date in files
and tree modes (tests only; CI never sets it).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import guardlib
from guardlib import FileEntry, Finding, Manifest

_ZERO = "0" * 40
_SYMLINK_MODE = "120000"
_SUBMODULE_MODE = "160000"


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], capture_output=True, check=check)


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _manifest_from_disk() -> Manifest:
    path = Path(guardlib.MANIFEST_PATH)
    return Manifest.parse(path.read_text(encoding="utf-8")) if path.is_file() else Manifest.empty()


def _read_disk(paths: list[str]) -> list[FileEntry]:
    entries = []
    for rel in paths:
        path = Path(rel)
        if path.is_symlink():
            entries.append(FileEntry(rel, os.readlink(path).encode(), symlink=True))
        elif path.is_file():
            entries.append(FileEntry(rel, path.read_bytes()))
    return entries


def _report(findings: list[Finding], suffixes: dict[Finding, str] | None = None) -> int:
    for f in findings:
        where = f.path + (suffixes or {}).get(f, "")
        print(f"GUARD {f.guard} {where}: {f.message}")
    if findings:
        print(f"\n{len(findings)} guard finding(s). See docs/platform/ci.md#guards.")
        return 1
    return 0


def _check_disk(entries: list[FileEntry], reveal: bool, ignore: set[str]) -> int:
    manifest = _manifest_from_disk()
    found = guardlib.check(entries, manifest, reveal=reveal, today=guardlib.today(), ignore=ignore)
    return _report(found)


def run_files(args: list[str]) -> int:
    ignore: set[str] = set()
    paths: list[str] = []
    it = iter(args)
    for arg in it:
        if arg == "--ignore":
            ignore.add(next(it, ""))
        else:
            paths.append(arg)
    marker_tracked = (
        _git("ls-files", "--error-unmatch", guardlib.REVEAL_MARKER, check=False).returncode == 0
    )
    marker_staged = (
        os.environ.get(guardlib.REVEAL_ENV) == "1" and Path(guardlib.REVEAL_MARKER).is_file()
    )
    return _check_disk(_read_disk(paths), marker_tracked or marker_staged, ignore)


def run_tree() -> int:
    tracked = [_decode_path(p) for p in _git("ls-files", "-z").stdout.split(b"\0") if p]
    reveal = guardlib.REVEAL_MARKER in tracked
    return _check_disk(_read_disk(tracked), reveal, set())


class _BlobReader:
    """`git cat-file --batch` wrapper: one long-lived process for all blob reads."""

    def __init__(self) -> None:
        self._proc = subprocess.Popen(
            ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )

    def read(self, sha: str) -> bytes:
        assert self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(f"{sha}\n".encode())
        self._proc.stdin.flush()
        header = self._proc.stdout.readline().split()
        if len(header) != 3:
            raise RuntimeError(f"git cat-file: unexpected header {header!r} for {sha}")
        data = self._proc.stdout.read(int(header[2]))
        self._proc.stdout.read(1)
        return data

    def close(self) -> None:
        if self._proc.stdin:
            self._proc.stdin.close()
        self._proc.wait()


@dataclass(frozen=True)
class _Change:
    commit: str
    day: date  # committer date, UTC
    path: str
    blob: str
    symlink: bool


def _changes(rev: str) -> Iterator[_Change]:
    """Every file added/modified by any commit reachable from rev. NUL-delimited, so paths with
    spaces, quotes or non-ASCII characters come through exactly (no Git path quoting)."""
    out = _git(
        "log", "-z", "--raw", "--no-abbrev", "--no-renames", "--root", "-m",
        "--format=commit %H %cI", rev,
    ).stdout  # fmt: skip
    tokens = out.split(b"\0")
    commit, day, i = "", date.min, 0
    while i < len(tokens):
        token = tokens[i].lstrip(b"\n")
        i += 1
        if token.startswith(b"commit "):
            _, sha, stamp = token.decode().split(" ", 2)
            commit, day = sha, datetime.fromisoformat(stamp).astimezone(UTC).date()
        elif token.startswith(b":"):
            _, dst_mode, _, dst_blob, status = token.decode().split()[:5]
            path = _decode_path(tokens[i])
            i += 1
            if status.startswith("D") or dst_blob == _ZERO or dst_mode == _SUBMODULE_MODE:
                continue
            yield _Change(commit, day, path, dst_blob, dst_mode == _SYMLINK_MODE)


def _history_manifest(rev: str, changes: list[_Change], reader: _BlobReader) -> Manifest:
    head = "HEAD" if rev.startswith("-") else rev  # --all: current manifest from HEAD
    shown = _git("show", f"{head}:{guardlib.MANIFEST_PATH}", check=False)
    manifest = Manifest.parse(shown.stdout.decode()) if shown.returncode == 0 else Manifest.empty()
    for change in changes:
        if change.path == guardlib.MANIFEST_PATH:
            manifest = manifest.with_retired(Manifest.parse(reader.read(change.blob).decode()))
    return manifest


def run_history(rev: str) -> int:
    reader = _BlobReader()
    reveal_cache: dict[str, bool] = {}
    seen: set[tuple[str, str, bool, bool]] = set()
    findings: dict[Finding, str] = {}
    try:
        changes = list(_changes(rev))
        manifest = _history_manifest(rev, changes, reader)
        for c in changes:
            if c.commit not in reveal_cache:
                probe = _git("cat-file", "-e", f"{c.commit}:{guardlib.REVEAL_MARKER}", check=False)
                reveal_cache[c.commit] = probe.returncode == 0
            reveal = reveal_cache[c.commit]
            key = (c.path, c.blob, reveal, c.day >= guardlib.REVEAL_NOT_BEFORE)
            if key in seen:
                continue
            seen.add(key)
            entry = FileEntry(c.path, reader.read(c.blob), symlink=c.symlink)
            for finding in guardlib.check([entry], manifest, reveal=reveal, today=c.day):
                findings.setdefault(finding, f"@{c.commit[:12]}")
    finally:
        reader.close()
    return _report(list(findings), findings)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"files", "tree", "history"}:
        print(__doc__, file=sys.stderr)
        return 2
    mode, rest = argv[0], argv[1:]
    try:
        if mode == "files":
            return run_files(rest)
        if mode == "tree":
            return run_tree()
        return run_history(rest[0] if rest else "HEAD")
    except (subprocess.CalledProcessError, RuntimeError, ValueError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        print(f"guards: {exc} {detail.decode(errors='replace')}".strip(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
