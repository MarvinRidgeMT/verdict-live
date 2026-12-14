#!/usr/bin/env python3
"""Run the repo guards (guardlib.py). Exit 0 clean, 1 findings, 2 usage/git error.

  check.py files [--ignore GUARD]... PATH...
        pre-commit: the staged files (pre-commit has stashed unstaged edits).
        Reveal of a set = its marker tracked, or its marker file present AND
        VERDICT_REVEAL_HELDOUT=1. Every held-out set (v1, v2) is checked on its own.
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
from guardlib import FileEntry, Finding

_ZERO = "0" * 40
_SYMLINK_MODE = "120000"
_SUBMODULE_MODE = "160000"


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], capture_output=True, check=check)


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _manifests_from_disk() -> guardlib.Manifests:
    return guardlib.load_manifests(".")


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


def _check_disk(entries: list[FileEntry], revealed: frozenset[str], ignore: set[str]) -> int:
    manifests = _manifests_from_disk()
    found = guardlib.check(
        entries,
        manifests["v1"],
        reveal="v1" in revealed,
        today=guardlib.today(),
        ignore=ignore,
        manifests=manifests,
        revealed=revealed,
    )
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
    revealed = set()
    for hs in guardlib.HELDOUT_SETS:
        tracked = _git("ls-files", "--error-unmatch", hs.marker, check=False).returncode == 0
        staged = os.environ.get(guardlib.REVEAL_ENV) == "1" and Path(hs.marker).is_file()
        if tracked or staged:
            revealed.add(hs.name)
    return _check_disk(_read_disk(paths), frozenset(revealed), ignore)


def run_tree() -> int:
    tracked = [_decode_path(p) for p in _git("ls-files", "-z").stdout.split(b"\0") if p]
    have = set(tracked)
    revealed = frozenset(hs.name for hs in guardlib.HELDOUT_SETS if hs.marker in have)
    return _check_disk(_read_disk(tracked), revealed, set())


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


def _history_manifests(rev: str, changes: list[_Change], reader: _BlobReader) -> guardlib.Manifests:
    """Each set's manifest at the tip, plus every hash any earlier version of it registered."""
    head = "HEAD" if rev.startswith("-") else rev  # --all: current manifest from HEAD
    out: guardlib.Manifests = {}
    for hs in guardlib.HELDOUT_SETS:
        shown = _git("show", f"{head}:{hs.manifest_path}", check=False)
        text = shown.stdout.decode() if shown.returncode == 0 else ""
        manifest = guardlib.Manifest.parse(text, hs.prefix)
        for change in changes:
            if change.path == hs.manifest_path:
                older = guardlib.Manifest.parse(reader.read(change.blob).decode(), hs.prefix)
                manifest = manifest.with_retired(older)
        out[hs.name] = manifest
    return out


def run_history(rev: str) -> int:
    reader = _BlobReader()
    reveal_cache: dict[str, frozenset[str]] = {}
    seen: set[tuple[str, str, frozenset[str], tuple[bool, ...]]] = set()
    findings: dict[Finding, str] = {}
    try:
        changes = list(_changes(rev))
        manifests = _history_manifests(rev, changes, reader)
        for c in changes:
            if c.commit not in reveal_cache:
                reveal_cache[c.commit] = frozenset(
                    hs.name
                    for hs in guardlib.HELDOUT_SETS
                    if _git("cat-file", "-e", f"{c.commit}:{hs.marker}", check=False).returncode
                    == 0
                )
            revealed = reveal_cache[c.commit]
            after = tuple(c.day >= hs.not_before for hs in guardlib.HELDOUT_SETS)
            key = (c.path, c.blob, revealed, after)
            if key in seen:
                continue
            seen.add(key)
            entry = FileEntry(c.path, reader.read(c.blob), symlink=c.symlink)
            found = guardlib.check(
                [entry],
                manifests["v1"],
                reveal="v1" in revealed,
                today=c.day,
                manifests=manifests,
                revealed=revealed,
            )
            for finding in found:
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
