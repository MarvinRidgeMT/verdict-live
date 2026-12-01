#!/usr/bin/env python3
"""Scrub secrets from a runs/ folder before CI uploads it as an artifact (e2e workflow).

Deletes kubeconfigs, .env files, anything under .secrets/ and binary files (which can't be
scrubbed reliably); redacts API keys, bearer tokens and kubeconfig key data in text files.
The e2e workflow runs gitleaks over the result afterwards and refuses to upload on any hit.

  scrub_runs.py [RUNS_DIR]     default: runs
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REDACTED = "[REDACTED]"
_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.=/+]{16,}"),
    re.compile(r"(?im)^(\s*(?:-\s*)?token\s*:\s*[\"']?)[A-Za-z0-9_\-\.=/+]{16,}"),
    re.compile(r"(?i)(client-key-data\s*:\s*[\"']?)[A-Za-z0-9+/=]{20,}"),
    re.compile(
        r"(?i)((?:sie|superlinked|anthropic|openai)[_\-]?(?:api[_\-]?)?(?:key|token|secret)"
        r"[\"']?\s*[:=]\s*[\"']?)[A-Za-z0-9_\-\.]{12,}"
    ),
)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def _is_secret_file(path: Path) -> bool:
    name = path.name
    return (
        ".secrets" in path.parts
        or name.endswith(".kubeconfig")
        or name == "kubeconfig"
        or name == ".env"
        or (name.startswith(".env.") and not name.endswith((".example", ".sample", ".template")))
    )


def scrub(runs_dir: Path) -> dict[str, int]:
    report = {"removed": 0, "redacted": 0}
    if not runs_dir.is_dir():
        return report
    for path in sorted(p for p in runs_dir.rglob("*") if p.is_file() or p.is_symlink()):
        if not path.is_symlink() and not path.exists():
            continue  # was under a symlinked directory removed earlier in this loop
        if path.is_symlink():  # links can point anywhere outside runs/: never upload them
            path.unlink()
            report["removed"] += 1
            continue
        data = path.read_bytes()
        if _is_secret_file(path) or b"\0" in data[:8192]:
            path.unlink()
            report["removed"] += 1
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            path.unlink()
            report["removed"] += 1
            continue
        clean = redact(text)
        if clean != text:
            path.write_text(clean, encoding="utf-8")
            report["redacted"] += 1
    return report


def main(argv: list[str]) -> int:
    runs_dir = Path(argv[0] if argv else "runs")
    report = scrub(runs_dir)
    print(f"scrub: {runs_dir}: removed {report['removed']} file(s), redacted {report['redacted']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
