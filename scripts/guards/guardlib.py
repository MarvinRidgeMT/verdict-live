"""Repo guards (owner: Anish). Pure checks over (path, bytes); the CLI in check.py feeds them.

Guards:
- heldout:      no held-out faults, held-out ground truth or fault run state in Git, except in
                the reveal made by `make reveal-heldout` (marker file + every file's hash listed
                in faults/heldout.sha256 + not before REVEAL_NOT_BEFORE).
- heldout-hash: no file anywhere whose sha256 is listed in faults/heldout.sha256 (catches copies
                under other names), until the reveal.
                Both hold per held-out set (HELDOUT_SETS): v2's files live under
                faults/heldout-v2/, are registered in faults/heldout-v2.sha256, and stay blocked
                until v2's own reveal (`make reveal-heldout HELDOUT_SET=v2`), whatever v1 did.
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
from pathlib import Path, PurePosixPath

MAX_FILE_BYTES = 5 * 1024 * 1024
REVEAL_NOT_BEFORE = date(2026, 12, 3)
MANIFEST_PATH = "faults/heldout.sha256"
REVEAL_MARKER = "faults/heldout/REVEALED"
REVEAL_ENV = "VERDICT_REVEAL_HELDOUT"
TODAY_ENV = "VERDICT_GUARD_TODAY"  # tests only; CI never sets it


@dataclass(frozen=True)
class HeldoutSetSpec:
    """One held-out set as the guards see it (faults/heldout_sets.py has the full table;
    tests/test_heldout_sets.py checks the two agree)."""

    name: str
    prefix: str  # files of this set live under it
    manifest_path: str
    marker: str
    not_before: date


HELDOUT_SETS: tuple[HeldoutSetSpec, ...] = (
    HeldoutSetSpec("v1", "faults/heldout/", MANIFEST_PATH, REVEAL_MARKER, REVEAL_NOT_BEFORE),
    HeldoutSetSpec(
        "v2",
        "faults/heldout-v2/",
        "faults/heldout-v2.sha256",
        "faults/heldout-v2/REVEALED",
        date(2026, 12, 17),
    ),
)
SETS_BY_NAME = {hs.name: hs for hs in HELDOUT_SETS}
MANIFEST_PATHS = frozenset(hs.manifest_path for hs in HELDOUT_SETS)
SET_ENV = "HELDOUT_SET"
# Any later set's name in a path part puts it in that set: faults/heldout-v2/, heldout_v2.json.
_LATER_SET_PART = {
    hs.name: re.compile(rf"held[-_]?out[-_]?{hs.name}\b", re.IGNORECASE) for hs in HELDOUT_SETS[1:]
}


def set_of(path: str) -> HeldoutSetSpec:
    """The held-out set a held-out path belongs to: a later set when its name is in the path
    (faults/heldout-v2/...), else v1 (which also owns faults/.runs/)."""
    for name, pattern in _LATER_SET_PART.items():
        if any(pattern.search(part) for part in PurePosixPath(path).parts[1:]):
            return SETS_BY_NAME[name]
    return HELDOUT_SETS[0]


def selected_set(env: dict[str, str] | None = None) -> HeldoutSetSpec:
    name = ((os.environ if env is None else env).get(SET_ENV) or "v1").strip()
    if name not in SETS_BY_NAME:
        raise ValueError(f"{SET_ENV}={name!r}: known sets are {sorted(SETS_BY_NAME)}")
    return SETS_BY_NAME[name]


_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_SHA_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")

_ALLOWED_ENV_SUFFIXES = (".example", ".sample", ".template")

# Files the gt-path guard reads (code and config). Markdown and other prose are not scanned.
_CODE_SUFFIXES = frozenset(
    ".py .pyi .sh .bash .zsh .js .mjs .cjs .ts .tsx .jsx .go .rs .rb .java .kt "
    ".yaml .yml .json .jsonl .toml .cfg .ini .env .conf .tpl .j2 .sql .ipynb .mk".split()
)
_CODE_NAMES = frozenset({"Makefile", "Dockerfile", "Containerfile", "Justfile", "Procfile"})
_GT_EXEMPT_PREFIXES = (
    "faults/",
    "eval/",
    "verdict_eval/",
    "audit/",  # P9 leakage audit greps for these paths on purpose
    "tests/",
    "docs/",
    "scripts/guards/",
    "scripts/ci/",
    ".github/",
)
_GT_EXEMPT_FILES = frozenset(
    {
        "CLAUDE.md",
        "pyproject.toml",  # package excludes keep ground truth out of the wheel
        "conftest.py",
        ".gitignore",
        ".gitleaks.toml",
        ".pre-commit-config.yaml",
    }
)
_PROTECTED = r"(?:ground_truth|held[-_]?out|\.runs)"
_GT_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # faults/ground_truth, faults\heldout, faults.ground_truth (imports), faults/.runs
        rf"\bfaults\s*[/\\.]\s*{_PROTECTED}\b",
        # Path("faults") / "ground_truth", join("faults", "heldout"), "faults" + "/ground_truth"
        rf"""["']faults/?["']\s*\)?\s*[,/+]\s*["']/?{_PROTECTED}""",
        # a protected name joined onto a variable: root / "ground_truth", join(base, "heldout")
        rf"""(?:/|\bjoin\([^)\n]*,)\s*["']{_PROTECTED}/?["']""",
        # a protected name as a path segment inside any string: "../ground_truth/x.json"
        rf"""["'][^"'\n]*(?:/{_PROTECTED}\b|\b{_PROTECTED}/)[^"'\n]*["']""",
        # globs over the faults tree: glob("faults/**/*.yaml"), "faults/*"
        r"\bfaults/\*",
    )
)
# Narrow exceptions for historical false positives found by `make prepublic-scan`.  These are
# exact, non-executable statements that describe data the program cannot read, or point at the
# published results write-up rather than a fault definition.  Matching both path and stripped
# line keeps every other line in these files (and every future edit) under the normal guard.
_GT_SAFE_LINES = {
    "verdict_demo/console/scoreboard.json": frozenset(
        {
            '"variants_source": "claude/results/heldout-2026-12-03.md '
            '(29 variants, paired head-to-head)",'
        }
    ),
    "verdict_demo/console/site/data.js": frozenset(
        {
            '"variants_source": "claude/results/heldout-2026-12-03.md '
            '(29 variants, paired head-to-head)",'
        }
    ),
    "postmortem/load.py": frozenset(
        {
            "Only this folder is read: never results/, faults/ground_truth/, faults/heldout/ or "
            "faults/.runs/.",
            'REPO_ROOT / p for p in ("faults/ground_truth", "faults/heldout", "faults/.runs", '
            '"results")',
        }
    ),
    # The v1-vs-v2 results write-up (`make results HELDOUT_SET=v2`), not a fault definition.
    "verdict_demo/config.py": frozenset({'COMPARISON_FILE = "results/heldout-v2.md"'}),
    "agent/llm.py": frozenset(
        {
            "Bash so the model can't open repo files such as faults/ground_truth/; `--restricted` "
            "and",
        }
    ),
}
# Plain words like "heldout" or "ground_truth" on their own are eval vocabulary (a split name,
# a field) and are allowed; only path-like uses are flagged.
# A symlink whose target reaches the faults dir or its protected parts (target text, any depth).
_GT_LINK_TARGET = re.compile(r"(^|/)faults/?$|(^|/)faults/(ground_truth|heldout|\.runs)(/|$)")
# Platform make files may wire the injector to ground truth; Makefiles anywhere else are scanned.
_PLATFORM_MAKE = ("platform/", "scripts/")


@dataclass(frozen=True)
class FileEntry:
    path: str
    data: bytes  # for a symlink: the link target
    symlink: bool = False


@dataclass(frozen=True)
class Finding:
    guard: str
    path: str
    message: str


@dataclass(frozen=True)
class Manifest:
    """Hashes of held-out files, from faults/heldout.sha256 (sha256sum format).

    `retired` holds hashes from earlier versions of the manifest: once registered, a hash stays
    blocked, so dropping a line can't un-hide a copy committed earlier.
    """

    by_path: dict[str, str]
    retired: frozenset[str] = frozenset()

    @property
    def hashes(self) -> frozenset[str]:
        return frozenset(self.by_path.values()) | self.retired

    def with_retired(self, older: Manifest) -> Manifest:
        return Manifest(self.by_path, self.retired | older.hashes)

    @classmethod
    def parse(cls, text: str, prefix: str = "faults/heldout/") -> Manifest:
        """`prefix` is the set's dir: relative paths in the file are relative to it."""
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
                path = f"{prefix}{path}"
            by_path[path] = digest
        return cls(by_path)

    @classmethod
    def empty(cls) -> Manifest:
        return cls({})


Manifests = dict[str, Manifest]


def load_manifests(root: Path | str = ".") -> Manifests:
    """Every set's manifest from disk (empty where its hash file does not exist yet)."""
    out: Manifests = {}
    for hs in HELDOUT_SETS:
        f = Path(root) / hs.manifest_path
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
        out[hs.name] = Manifest.parse(text, hs.prefix)
    return out


def today() -> date:
    """UTC today. TODAY_ENV overrides it for tests, never inside GitHub Actions."""
    override = os.environ.get(TODAY_ENV)
    if override and os.environ.get("GITHUB_ACTIONS") != "true":
        return date.fromisoformat(override)
    return datetime.now(UTC).date()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_HELDOUT_PART = re.compile(r"held[-_]?out", re.IGNORECASE)


def is_heldout_name(path: str) -> bool:
    """Held-out faults or held-out ground truth under faults/: anything inside a directory whose
    name says held-out, or a data file whose name does. Python modules named for held-out
    handling (faults/heldout.py, test_heldout.py) are code, not data, and are allowed."""
    if path in MANIFEST_PATHS or not path.startswith("faults/"):
        return False
    p = PurePosixPath(path)
    if any(_HELDOUT_PART.search(part) for part in p.parts[1:-1]):
        return True
    return bool(_HELDOUT_PART.search(p.name)) and p.suffix not in {".py", ".pyi"}


def is_heldout_path(path: str) -> bool:
    """is_heldout_name, or fault run state under faults/.runs/."""
    parts = PurePosixPath(path).parts
    if len(parts) > 1 and parts[0] == "faults" and parts[1].lower() == ".runs":
        return True
    return is_heldout_name(path)


_KUBECONFIG_NAME = re.compile(r"^(kubeconfig|.+\.kubeconfig)(\.ya?ml)?$|^kubeconfig[-_.].*\.ya?ml$")


def is_secret_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name
    if ".secrets" in p.parts[:-1] or name == ".envrc":
        return True
    if _KUBECONFIG_NAME.match(name):
        return True
    if name.endswith(_ALLOWED_ENV_SUFFIXES):
        return False
    # (not *.env: platform/versions.env holds version pins; gitleaks checks content everywhere)
    return name == ".env" or name.startswith(".env.")


def _gt_exempt(path: str) -> bool:
    p = PurePosixPath(path)
    if path.startswith(_GT_EXEMPT_PREFIXES) or p.name in _GT_EXEMPT_FILES or path == "Makefile":
        return True
    if p.suffix == ".mk" and path.startswith(_PLATFORM_MAKE):
        return True
    if p.suffix in {".md", ".txt", ".rst"}:
        return True
    if "tests" in p.parts[:-1]:
        return True
    return p.name.startswith("test_") or p.stem.endswith("_test")


def _as_code_text(path: str, data: bytes) -> str | None:
    """Decoded text if this file is code/config worth scanning, else None (binary, prose)."""
    if b"\0" in data[:8192]:
        return None
    is_script = data.startswith(b"#!")
    p = PurePosixPath(path)
    if p.suffix not in _CODE_SUFFIXES and p.name not in _CODE_NAMES and not is_script:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _heldout_findings(
    f: FileEntry, manifests: Manifests, revealed: frozenset[str], today: date
) -> list[Finding]:
    if not is_heldout_path(f.path):
        return []
    hs = set_of(f.path)
    manifest = manifests.get(hs.name, Manifest.empty())
    if hs.name not in revealed:
        how = "`make reveal-heldout`" + ("" if hs.name == "v1" else f" HELDOUT_SET={hs.name}")
        return [
            Finding(
                "heldout",
                f.path,
                "held-out faults, held-out ground truth and fault run state stay out of Git "
                f"until {how} (pre-registration)",
            )
        ]
    if today < hs.not_before:
        return [Finding("heldout", f.path, f"reveal not allowed before {hs.not_before}")]
    if f.path == hs.marker or manifest.by_path.get(f.path) == sha256(f.data):
        return []
    return [
        Finding("heldout", f.path, f"reveal: path and hash not registered in {hs.manifest_path}")
    ]


def _hash_findings(f: FileEntry, manifests: Manifests, revealed: frozenset[str]) -> list[Finding]:
    if not f.data or is_heldout_path(f.path):
        return []
    digest = sha256(f.data)
    if digest == _EMPTY_SHA256:
        return []
    for hs in HELDOUT_SETS:
        manifest = manifests.get(hs.name)
        if hs.name in revealed or manifest is None or digest not in manifest.hashes:
            continue
        matches = sorted(p for p, h in manifest.by_path.items() if h == digest)
        source = matches[0] if matches else f"a hash once registered in {hs.manifest_path}"
        return [Finding("heldout-hash", f.path, f"content matches held-out file {source}")]
    return []


def _gt_link_findings(f: FileEntry) -> list[Finding]:
    if f.path.startswith(("faults/", "eval/")):
        return []
    target = f.data.decode("utf-8", errors="replace").replace("\\", "/")
    if not _GT_LINK_TARGET.search(target):
        return []
    return [Finding("gt-path", f.path, f"symlink to {target} reaches ground truth / held-out")]


def _gt_findings(f: FileEntry) -> list[Finding]:
    if f.symlink:
        return _gt_link_findings(f)
    if _gt_exempt(f.path):
        return []
    text = _as_code_text(f.path, f.data)
    if text is None:
        return []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.strip() in _GT_SAFE_LINES.get(f.path, ()):
            continue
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
    files: Sequence[FileEntry],
    manifest: Manifest,
    *,
    reveal: bool,
    today: date,
    ignore: frozenset[str] | set[str] = frozenset(),
    manifests: Manifests | None = None,
    revealed: frozenset[str] | set[str] | None = None,
) -> list[Finding]:
    """Run every guard over `files`. `reveal` = this tree carries v1's reveal marker.

    `manifests` / `revealed` give every held-out set's manifest and the sets whose marker this
    tree carries; when left out, `manifest` and `reveal` describe v1 and later sets are
    unregistered and unrevealed (so their files are still blocked).
    `ignore` names guards to skip (e2e uses it to allow big trace files in run artifacts).
    """
    sets = {"v1": manifest, **(manifests or {})}
    shown = frozenset(revealed) if revealed is not None else frozenset({"v1"} if reveal else ())
    findings: list[Finding] = []
    for f in files:
        findings += _heldout_findings(f, sets, shown, today)
        findings += _hash_findings(f, sets, shown)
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
    return [f for f in findings if f.guard not in ignore]
