"""Cross-reference checks between artifacts (Part B).

Each check returns messages naming the producer, the consumer and the exact field.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from integration.mocks.manifests import PATCH_PREFIX

AGENT = "agent (Sid)"


def patch_violations(verdict: dict[str, Any], manifests_root: Path) -> list[str]:
    """The verdict's fix.patch must apply cleanly (`git apply --check`) to the manifests."""
    fix = verdict.get("fix")
    if not fix:
        return []
    with tempfile.TemporaryDirectory(prefix="verdict-patch-") as tmp:
        target = Path(tmp) / PATCH_PREFIX
        if manifests_root.exists():
            shutil.copytree(manifests_root, target)
        else:
            target.mkdir(parents=True)
        proc = subprocess.run(
            ["git", "apply", "--check", "--verbose", "-"],
            input=fix["patch"],
            capture_output=True,
            text=True,
            cwd=tmp,
            timeout=30,
        )
    # --verbose prints "Checking patch <path>..." per file; no such line means git skipped it.
    if proc.returncode == 0 and "Checking patch" in proc.stderr:
        return []
    detail = (proc.stderr.strip() or "git apply checked no file").splitlines()[-1]
    return [
        f"{AGENT} -> verify apply-and-check (Anish, P3): verdict.json field 'fix.patch' "
        f"does not apply to {manifests_root}: {detail}"
    ]
