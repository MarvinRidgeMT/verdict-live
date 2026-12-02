"""Test helpers for agent/gate (kept out of tests/ so test modules can import them,
like verdict_common/audit_testkit.py). Never imported by runtime code."""

from __future__ import annotations

import subprocess
from pathlib import Path

CART = "platform/manifests/boutique/cartservice.yaml"
FRONTEND = "platform/manifests/boutique/frontend.yaml"
INC = "inc-0123456789ab"
EV = "ev-aaaaaaaaaaaa"

EditMap = dict[str, tuple[str, str]]
RAISE_CART_MEMORY: EditMap = {CART: ("memory: 256Mi", "memory: 384Mi")}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def make_diff(repo: Path, edits: EditMap) -> str:
    """Apply text replacements to files, return `git diff`, restore the clean tree."""
    for rel, (old, new) in edits.items():
        path = repo / rel
        text = path.read_text()
        assert old in text, f"{old!r} not in {rel}"
        path.write_text(text.replace(old, new, 1))
    diff = git(repo, "diff")
    git(repo, "checkout", "--", ".")
    return diff
