"""Repo guards (owner: Anish). Pure checks over (path, bytes); the CLI in check.py feeds them.

Guards:
- heldout:      no held-out faults, held-out ground truth or fault run state in Git, except in
                the reveal made by `make reveal-heldout` (marker file + every file's hash listed
                in faults/heldout.sha256 + not before REVEAL_NOT_BEFORE).
- heldout-hash: no file anywhere whose sha256 is listed in faults/heldout.sha256 (catches copies
                under other names), until the reveal.
- secret-path:  no .env, *.kubeconfig or .secrets/ files (secret *content* is gitleaks' job).
- gt-path:      agent-facing code must not reference faults/ground_truth, faults/heldout or
                faults/.runs. Allowlisted: faults/, eval/ (verdict_eval), tests, docs, CI config.
- large-file:   nothing over 5 MiB.

Changing an allowlist here needs Anish's review (CODEOWNERS on scripts/guards/).
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import PurePosixPath

MAX_FILE_BYTES = 5 * 1024 * 1024
REVEAL_NOT_BEFORE = date(2026, 12, 6)
MANIFEST_PATH = "faults/heldout.sha256"
REVEAL_MARKER = "faults/heldout/REVEALED"
REVEAL_ENV = "VERDICT_REVEAL_HELDOUT"
TODAY_ENV = "VERDICT_GUARD_TODAY"  # tests only; CI never sets it

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_SHA_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")

_ALLOWED_ENV_SUFFIXES = (".example", ".sample", ".template")

# Files the gt-path guard reads (code and config). Markdown and other prose are not scanned.
_CODE_SUFFIXES = frozenset(
    ".py .pyi .sh .bash .zsh .js .mjs .cjs .ts .tsx .jsx .go .rs .rb .java .kt "
    ".yaml .yml .json .jsonl .toml .cfg .ini .env .conf .tpl .j2 .sql .ipynb".split()
)
_GT_EXEMPT_PREFIXES = (
    "faults/",
    "eval/",
    "tests/",
    "docs/",
    "scripts/guards/",
    ".github/",
)
_GT_EXEMPT_FILES = frozenset(
    {
        "Makefile",
        "CLAUDE.md",
        "conftest.py",
        ".gitignore",
        ".gitleaks.toml",
        ".pre-commit-config.yaml",
    }
)
_GT_PATTERNS = (
    # faults/ground_truth, faults\heldout, faults.ground_truth (imports), faults/.runs
    re.compile(r"\bfaults\s*[/\\.]\s*(ground_truth|heldout|\.runs)\b"),
    # Path("faults") / "ground_truth", os.path.join("faults", "heldout")
    re.compile(r"""["']faults["']\s*\)?\s*[,/]\s*["'](ground_truth|heldout|\.runs)["']"""),
    # a bare "ground_truth" / "heldout" / ".runs" string literal (joined onto a variable)
    re.compile(r"""["'](ground_truth|heldout|\.runs)/?["']"""),
)


@dataclass(frozen=True)
class FileEntry:
    path: str
    data: bytes


@dataclass(frozen=True)
class Finding:
    guard: str
    path: str
    message: str


@dataclass(frozen=True)
class Manifest:
    """Hashes of held-out files, from faults/heldout.sha256 (sha256sum format)."""

    by_path: dict[str, str]

    @property
    def hashes(self) -> frozenset[str]:
        return frozenset(self.by_path.values())

    @classmethod
    def parse(cls, text: str) -> Manifest:
        by_path: dict[str, str] = {}
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = _SHA_LINE.match(line)
            if match is None:
                raise ValueError(f"{MANIFEST_PATH}: not '<sha256>  <path>': {line!r}")
            digest, path = match.group(1).lower(), match.group(2).strip()
            path = path.removeprefix("./")
            if not path.startswith("faults/"):
                path = f"faults/heldout/{path}"
            by_path[path] = digest
        return cls(by_path)

    @classmethod
    def empty(cls) -> Manifest:
        return cls({})


def today() -> date:
    override = os.environ.get(TODAY_ENV)
    return date.fromisoformat(override) if override else datetime.now(UTC).date()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_heldout_path(path: str) -> bool:
    if path == MANIFEST_PATH or not path.startswith("faults/"):
        return False
    parts = PurePosixPath(path).parts[1:]
    if parts and parts[0] == ".runs":
        return True
    return any(part.startswith("heldout") for part in parts)


def is_secret_path(path: str) -> bool:
    p = PurePosixPath(path)
    if p.parts and p.parts[0] == ".secrets":
        return True
    if p.suffix == ".kubeconfig" or p.name == "kubeconfig":
        return True
    if p.name == ".env":
        return True
    return p.name.startswith(".env.") and not p.name.endswith(_ALLOWED_ENV_SUFFIXES)


def _gt_exempt(path: str) -> bool:
    p = PurePosixPath(path)
    if path.startswith(_GT_EXEMPT_PREFIXES) or p.name in _GT_EXEMPT_FILES:
        return True
    if p.suffix in {".md", ".mk", ".txt", ".rst"}:
        return True
    if "tests" in p.parts[:-1]:
        return True
    return p.name.startswith("test_") or p.stem.endswith("_test")


def _as_code_text(path: str, data: bytes) -> str | None:
    """Decoded text if this file is code/config worth scanning, else None (binary, prose)."""
    if b"\0" in data[:8192]:
        return None
    is_script = data.startswith(b"#!")
    if PurePosixPath(path).suffix not in _CODE_SUFFIXES and not is_script:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _heldout_findings(f: FileEntry, manifest: Manifest, reveal: bool, today: date) -> list[Finding]:
    if not is_heldout_path(f.path):
        return []
    if not reveal:
        return [
            Finding(
                "heldout",
                f.path,
                "held-out faults, held-out ground truth and fault run state stay out of Git "
                "until `make reveal-heldout` (pre-registration)",
            )
        ]
    if today < REVEAL_NOT_BEFORE:
        return [Finding("heldout", f.path, f"reveal not allowed before {REVEAL_NOT_BEFORE}")]
    if f.path == REVEAL_MARKER or sha256(f.data) in manifest.hashes:
        return []
    return [Finding("heldout", f.path, f"reveal: hash not listed in {MANIFEST_PATH}")]


def _hash_findings(f: FileEntry, manifest: Manifest, reveal: bool) -> list[Finding]:
    if reveal or not f.data or is_heldout_path(f.path):
        return []
    digest = sha256(f.data)
    if digest == _EMPTY_SHA256:
        return []
    matches = sorted(p for p, h in manifest.by_path.items() if h == digest)
    if not matches:
        return []
    return [Finding("heldout-hash", f.path, f"content matches held-out file {matches[0]}")]


def _gt_findings(f: FileEntry) -> list[Finding]:
    if _gt_exempt(f.path):
        return []
    text = _as_code_text(f.path, f.data)
    if text is None:
        return []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for pattern in _GT_PATTERNS:
            if pattern.search(line):
                return [
                    Finding(
                        "gt-path",
                        f.path,
                        f"line {lineno} references ground truth / held-out / fault run state; "
                        "agent-facing code must never reach them",
                    )
                ]
    return []


def check(
    files: Sequence[FileEntry], manifest: Manifest, *, reveal: bool, today: date
) -> list[Finding]:
    """Run every guard over `files`. `reveal` = this tree carries the reveal marker."""
    findings: list[Finding] = []
    for f in files:
        findings += _heldout_findings(f, manifest, reveal, today)
        findings += _hash_findings(f, manifest, reveal)
        if is_secret_path(f.path):
            findings.append(
                Finding("secret-path", f.path, "secrets, .env and kubeconfig files never go in Git")
            )
        findings += _gt_findings(f)
        if len(f.data) > MAX_FILE_BYTES:
            findings.append(
                Finding(
                    "large-file",
                    f.path,
                    f"{len(f.data):,} bytes > 5 MiB; archive data/run folders outside Git",
                )
            )
    return findings
