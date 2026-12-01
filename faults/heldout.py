"""Held-out pre-registration: hash the private files now, reveal and verify them on Dec 6.

heldout.sha256 holds one line per file ("<sha256>  <path relative to faults/heldout>") and a last
line "<sha256>  ALL", which is the hash of every file's bytes concatenated in sorted path order.
File names are opaque (hx-xxxxxx.yaml), so the committed hash file reveals nothing.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import shutil
from pathlib import Path

from faults import paths

ALL = "ALL"
CODE = "CODE"
# Code that decides what a held-out spec does. Its hash is pre-registered with the specs; a later
# change isn't fatal (bugs get fixed) but `reveal` lists it so it is declared under Deviations.
CODE_PATHS = (
    "engine.py",
    "ops.py",
    "manifests.py",
    "model.py",
    "authors.py",
    "causes.yaml",
    "families",
)
OPAQUE_ID = re.compile(r"^hx-[0-9a-f]{6}$")


class HeldoutError(RuntimeError):
    pass


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.yaml") if p.is_file())


def compute(root: Path) -> dict[str, str]:
    files = _files(root)
    if not files:
        raise HeldoutError(f"no held-out files under {root}")
    hashes: dict[str, str] = {}
    total = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        hashes[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
        total.update(data)
    hashes[ALL] = total.hexdigest()
    return hashes


NONCE_PREFIX = "# nonce: "


def add_nonces(root: Path) -> int:
    """Prepend a random 128-bit nonce comment to every held-out file that lacks one.

    The specs are machine-dumped YAML with no free text, so without a salt their SHA-256 could
    be brute-forced back to the content (family x target x params is a small space).
    """
    added = 0
    for path in _files(root):
        text = path.read_text()
        if not text.startswith(NONCE_PREFIX):
            path.write_text(f"{NONCE_PREFIX}{secrets.token_hex(16)}\n{text}")
            added += 1
    return added


def code_hash(faults_dir: Path | None = None) -> str:
    base = faults_dir or paths.FAULTS_DIR
    files: list[Path] = []
    for rel in CODE_PATHS:
        target = base / rel
        files += sorted(target.rglob("*.py")) if target.is_dir() else [target]
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(base).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def code_changed(hash_file: Path | None = None, faults_dir: Path | None = None) -> bool:
    """True if the pre-registered code hash differs from the code on disk now."""
    recorded = read_hash_file(hash_file).get(CODE)
    return recorded is not None and recorded != code_hash(faults_dir)


def write_hash_file(root: Path | None = None, out: Path | None = None) -> str:
    root = root or paths.HELDOUT_DIR
    out = out or paths.HELDOUT_HASH_FILE
    add_nonces(root)
    hashes = compute(root)
    for rel in hashes:
        if rel != ALL and not OPAQUE_ID.match(Path(rel).stem):
            raise HeldoutError(f"held-out file name {rel!r} is not opaque (want hx-xxxxxx)")
    lines = [f"{h}  {rel}" for rel, h in hashes.items() if rel != ALL]
    lines.append(f"{hashes[ALL]}  {ALL}")
    lines.append(f"{code_hash()}  {CODE}")
    out.write_text("\n".join(lines) + "\n")
    return hashes[ALL]


def read_hash_file(path: Path | None = None) -> dict[str, str]:
    path = path or paths.HELDOUT_HASH_FILE
    out = {}
    for line in path.read_text().splitlines():
        if line.strip():
            digest, rel = line.split(None, 1)
            out[rel.strip()] = digest
    return out


def verify(root: Path, hash_file: Path | None = None) -> None:
    expected = {k: v for k, v in read_hash_file(hash_file).items() if k != CODE}
    actual = compute(root)
    problems = []
    for rel in sorted(set(expected) | set(actual)):
        if expected.get(rel) != actual.get(rel):
            problems.append(
                f"{rel}: expected {expected.get(rel, 'missing')}, got {actual.get(rel, 'missing')}"
            )
    if problems:
        raise HeldoutError(
            "HELD-OUT HASH MISMATCH - the suite changed after pre-registration:\n  "
            + "\n  ".join(problems)
        )


def reveal(
    source: Path | None = None,
    hash_file: Path | None = None,
    spec_dest: Path | None = None,
    gt_dest: Path | None = None,
) -> list[str]:
    """Verify, copy specs to suite/heldout/ and ground truth to ground_truth/, verify again."""
    source = source or paths.HELDOUT_DIR
    spec_dest = spec_dest or paths.REVEALED_HELDOUT_DIR
    gt_dest = gt_dest or paths.GROUND_TRUTH_DIR
    verify(source, hash_file)
    spec_dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for path in _files(source):
        rel = path.relative_to(source)
        dest = (gt_dest if rel.parts[0] == "ground_truth" else spec_dest) / rel.name
        if dest.exists() and dest.read_bytes() != path.read_bytes():
            raise HeldoutError(f"{dest} already exists with different content")
        shutil.copyfile(path, dest)
        if hashlib.sha256(dest.read_bytes()).digest() != hashlib.sha256(path.read_bytes()).digest():
            raise HeldoutError(f"copy of {rel} does not match its source")
        copied.append(str(dest))
    return copied


def listed_spec_count(hash_file: Path | None = None) -> int:
    """Number of held-out specs (not ground truth) listed in the committed hash file."""
    path = hash_file or paths.HELDOUT_HASH_FILE
    if not path.exists():
        return 0
    return sum(1 for rel in read_hash_file(path) if rel not in (ALL, CODE) and "/" not in rel)
