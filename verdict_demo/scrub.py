"""Find (and optionally redact) API keys and tokens before raw data is published.

`check` exits 1 if anything matches and prints file:line and the pattern name, never the
secret. `redact` rewrites matching files in place with `[REDACTED:<pattern>]`.
Also matches the literal values of the env vars in config.SECRET_ENV_VARS (SIE_API_KEY,
CLAUDE_CODE_OAUTH_TOKEN, ANTHROPIC_API_KEY) when they are set, which catches key formats no
regex knows about.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from re import Pattern

from verdict_demo import config, sh

PATTERNS: tuple[tuple[str, Pattern[str]], ...] = (
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("sk-style-key", re.compile(r"\bsk-[A-Za-z0-9]{32,}\b")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/]{20,}=*")),
    (
        "kubeconfig-secret",
        re.compile(
            r"(?i)\b(client-key-data|client-certificate-data|token)\s*:\s*[\"']?[A-Za-z0-9._\-+/=]{20,}"
        ),
    ),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "api-key-assignment",
        re.compile(
            r"(?i)[\"']?\b(api[_-]?key|x-api-key|secret|password)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{16,}"
        ),
    ),
)

# Never scan these: binary outputs and dependency/tool caches.
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".svgz", ".zip", ".gz", ".ico"}
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}
MIN_LITERAL_LEN = 8


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    pattern: str


def literal_patterns(env: Mapping[str, str]) -> list[tuple[str, Pattern[str]]]:
    found = []
    for key in config.SECRET_ENV_VARS:
        value = env.get(key, "").strip()
        if len(value) >= MIN_LITERAL_LEN:
            found.append((f"value-of-{key}", re.compile(re.escape(value))))
    return found


def iter_files(paths: Iterable[Path]) -> Iterator[Path]:
    for root in paths:
        if root.is_file():
            yield root
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and not (set(path.parts) & SKIP_DIRS):
                yield path


def scan_text(text: str, patterns: Sequence[tuple[str, Pattern[str]]]) -> list[tuple[int, str]]:
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        hits.extend((number, name) for name, rx in patterns if rx.search(line))
    return hits


def _readable(path: Path) -> str:
    if path.suffix.lower() in SKIP_SUFFIXES:
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""


def scan(paths: Iterable[Path], env: Mapping[str, str]) -> list[Finding]:
    patterns = list(PATTERNS) + literal_patterns(env)
    return [
        Finding(path, number, name)
        for path in iter_files(paths)
        for number, name in scan_text(_readable(path), patterns)
    ]


def redact_text(text: str, patterns: Sequence[tuple[str, Pattern[str]]]) -> str:
    for name, rx in patterns:
        text = rx.sub(f"[REDACTED:{name}]", text)
    return text


def redact(paths: Iterable[Path], env: Mapping[str, str]) -> list[Path]:
    patterns = list(PATTERNS) + literal_patterns(env)
    changed = []
    for path in iter_files(paths):
        text = _readable(path)
        if not text:
            continue
        cleaned = redact_text(text, patterns)
        if cleaned != text:
            path.write_text(cleaned, encoding="utf-8")
            changed.append(path)
    return changed


def default_paths(repo: Path) -> list[Path]:
    """Every git-tracked file plus the raw results we publish (gitignored while running)."""
    listed = sh.run(("git", "-C", str(repo), "ls-files"), timeout=30)
    paths = [repo / name for name in listed.out.splitlines() if name] if listed.ok else [repo]
    raw = repo / config.RESULTS_RAW_DIR
    if raw.exists():
        paths.append(raw)
    return [p for p in paths if p.exists()]


def main_check(repo: Path, paths: Sequence[Path]) -> int:
    targets = list(paths) or default_paths(repo)
    findings = scan(targets, os.environ)
    for finding in findings:
        print(f"{finding.path}:{finding.line}: possible secret ({finding.pattern})")
    if findings:
        print(
            f"✗ scrub-check: {len(findings)} possible secret(s). Remove them, or run "
            "`make scrub` to redact files under results/raw/, then check again."
        )
        return 1
    print(f"✓ scrub-check: no secrets found in {len(targets)} path(s)")
    return 0


def main_redact(repo: Path, paths: Sequence[Path]) -> int:
    targets = list(paths) or [repo / config.RESULTS_RAW_DIR]
    changed = redact(targets, os.environ)
    for path in changed:
        print(f"redacted: {path}")
    print(f"✓ scrub: {len(changed)} file(s) changed")
    return 0
