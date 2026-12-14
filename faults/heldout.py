"""Held-out pre-registration: salt and hash the private files now, verify them later.

`HELDOUT_SET=v2` selects the second set (faults/heldout_sets.py): the same functions then read
and write faults/heldout-v2/ and faults/heldout-v2.sha256; v1's files are untouched.

heldout.sha256 is in sha256sum format, one line per file ("<sha256>  <path relative to
faults/heldout>"), so P10's repo guards and `make reveal-heldout`
(scripts/guards/reveal_heldout.py, which commits the files in place on Dec 6) read it directly.
Two summary lines are comments: `# ALL <sha>` (every file's bytes concatenated in sorted path
order; quoted in PREREGISTRATION.md) and `# CODE <sha>` (the injector code, see `code_hash`).
File names are opaque (hx-xxxxxx.yaml), so the committed hash file reveals nothing.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from pathlib import Path

from faults import heldout_sets, paths

ALL = "ALL"
CODE = "CODE"
# Code that decides what a held-out spec does or how it is scored. Its hash is pre-registered
# with the specs; a later change isn't fatal (bugs get fixed), but `verify-heldout` reports it so
# the diff is declared under Deviations.
# Every held-out set's private dir is data, not code (heldout-v2 may sit on disk beside v1).
CODE_EXCLUDE = (
    "tests",
    *sorted(heldout_sets.dir_names()),
    "suite",
    "ground_truth",
    ".runs",
    "testing.py",
)


def _code_files(base: Path) -> list[Path]:
    return sorted(
        p
        for p in base.rglob("*")
        if p.is_file()
        and p.suffix in (".py", ".yaml", ".mk")
        and not any(part in CODE_EXCLUDE for part in p.relative_to(base).parts)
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
    digest = hashlib.sha256()
    for path in _code_files(base):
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
    lines.append(f"# {ALL} {hashes[ALL]}")
    lines.append(f"# {CODE} {code_hash()}")
    out.write_text("\n".join(lines) + "\n")
    return hashes[ALL]


def read_hash_file(path: Path | None = None) -> dict[str, str]:
    """Per-file hashes plus the ALL and CODE summaries (stored as `# ALL <sha>` comments so
    P10's guard, which reads this file in sha256sum format, sees only real files)."""
    path = path or paths.HELDOUT_HASH_FILE
    out = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "#" and parts[1] in (ALL, CODE):
            out[parts[1]] = parts[2]
        elif len(parts) == 2 and not line.startswith("#"):
            out[parts[1]] = parts[0]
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


def listed_spec_count(hash_file: Path | None = None) -> int:
    """Number of held-out specs (not ground truth) listed in the committed hash file."""
    path = hash_file or paths.HELDOUT_HASH_FILE
    if not path.exists():
        return 0
    return sum(1 for rel in read_hash_file(path) if rel not in (ALL, CODE) and "/" not in rel)
