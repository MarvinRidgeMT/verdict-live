#!/usr/bin/env python3
"""`make reveal-heldout`: the one sanctioned commit of the held-out fault suite.

Refuses unless: today >= REVEAL_NOT_BEFORE (2026-12-03), nothing else is staged, every entry in
faults/heldout.sha256 exists on disk with the registered hash, and no unregistered held-out file
(any path under faults/ naming held-out) is on disk. Then writes the marker
faults/heldout/REVEALED, force-adds faults/heldout/ and every registered path (git-ignored),
and commits with VERDICT_REVEAL_HELDOUT=1 so the pre-commit guard allows it.
CI allows it because the commit's tree carries the marker and every hash matches.
It does not push. Review the commit, then push it yourself.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import guardlib
from guardlib import Manifest


class RevealError(Exception):
    pass


def _git(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, env=env)


def preflight(root: Path) -> tuple[Manifest, str]:
    """Return (manifest, manifest sha256) or raise RevealError naming every problem."""
    if guardlib.today() < guardlib.REVEAL_NOT_BEFORE:
        raise RevealError(f"reveal not allowed before {guardlib.REVEAL_NOT_BEFORE}")
    if _git("diff", "--cached", "--quiet").returncode != 0:
        raise RevealError("other changes are staged; the reveal commit must contain only it")
    manifest_file = root / guardlib.MANIFEST_PATH
    if not manifest_file.is_file():
        raise RevealError(f"{guardlib.MANIFEST_PATH} is missing; nothing was pre-registered")
    text = manifest_file.read_text(encoding="utf-8")
    manifest = Manifest.parse(text)
    if not manifest.by_path:
        raise RevealError(f"{guardlib.MANIFEST_PATH} lists no files")

    problems = []
    for rel, digest in sorted(manifest.by_path.items()):
        path = root / rel
        if not path.is_file():
            problems.append(f"missing: {rel}")
        elif guardlib.sha256(path.read_bytes()) != digest:
            problems.append(f"hash mismatch: {rel} changed after pre-registration")
    for path in sorted(p for p in (root / "faults").rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        if not guardlib.is_heldout_name(rel) or rel == guardlib.REVEAL_MARKER:
            continue
        if rel not in manifest.by_path:
            problems.append(f"{rel} is not in {guardlib.MANIFEST_PATH}")
    if problems:
        raise RevealError("\n  ".join(["refusing to reveal:", *problems]))
    return manifest, guardlib.sha256(text.encode("utf-8"))


def reveal(root: Path) -> str:
    manifest, manifest_sha = preflight(root)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    marker = root / guardlib.REVEAL_MARKER
    marker.write_text(f"revealed {stamp}\nmanifest-sha256 {manifest_sha}\n", encoding="utf-8")
    added = _git("add", "-f", "--", "faults/heldout", *sorted(manifest.by_path))
    if added.returncode != 0:
        raise RevealError(f"git add failed: {added.stderr}")
    env = {**os.environ, guardlib.REVEAL_ENV: "1"}
    message = (
        f"chore: reveal held-out fault suite ({len(manifest.by_path)} files)\n\n"
        f"Verdict-Reveal: heldout\nManifest-SHA256: {manifest_sha}\n"
    )
    committed = _git("commit", "-q", "-m", message, env=env)
    if committed.returncode != 0:
        raise RevealError(f"git commit failed: {committed.stdout}{committed.stderr}")
    return _git("rev-parse", "HEAD").stdout.strip()


def main() -> int:
    root = Path(_git("rev-parse", "--show-toplevel").stdout.strip() or ".")
    os.chdir(root)
    try:
        sha = reveal(root)
    except RevealError as exc:
        print(f"reveal-heldout: {exc}", file=sys.stderr)
        return 1
    print(f"reveal-heldout: committed {sha[:12]}. Review it, then push.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
