"""Leak scan: look for fault-suite vocabulary in everything a run exposes.

Test-side only. It reads faults/ to learn variant ids and family names; the incident builder and
verdict-read never do.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

# P2's leak-test vocabulary (P2 spec, Step 4) and family names (P2 spec, Step 3).
FAULT_WORDS = {
    "fault",
    "faults",
    "inject",
    "injected",
    "injector",
    "chaos",
    "test",
    "oom",
    "break",
    "heldout",
    "ground_truth",
    "groundtruth",
}
P2_FAMILIES = {
    "oom",
    "crashloop_env",
    "bad_probe",
    "stuck_rollout",
    "netpol_cascade",
    "latency",
    "configmap_typo",
    "wrong_selector",
    "benign_noise",
    "two_faults",
}
# Family names that are also ordinary symptom words in P1's alert rules (HighLatencyP95's
# summary says "latency"). Variant ids and fault words are never exempt.
SYMPTOM_WORDS = {"latency"}


def vocabulary(repo: Path) -> set[str]:
    """Variant ids and family names from faults/ (when present) plus P2's fault words."""
    words = set(FAULT_WORDS) | set(P2_FAMILIES)
    faults = repo / "faults"
    held = list(faults.glob("heldout/*.yaml")) + list(faults.glob("heldout-v2/*.yaml"))
    for spec in list(faults.glob("suite/**/*.yaml")) + held:
        try:
            doc = yaml.safe_load(spec.read_text()) or {}
        except yaml.YAMLError:
            continue
        words.update(str(doc[key]) for key in ("id", "family") if doc.get(key))
    words.update(p.stem for p in faults.glob("families/*.py") if p.stem != "__init__")
    return words - SYMPTOM_WORDS


def _pattern(word: str) -> re.Pattern[str]:
    # Case-sensitive with [A-Za-z0-9_-] boundaries, so Kubernetes' own "OOMKilled",
    # "ContainerOOMKilled" or "default-scheduler" don't count, while "oom" or "oom-cart-a" do.
    return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(word)}(?![A-Za-z0-9_-])")


def scan_text(text: str, words: set[str]) -> set[str]:
    return {w for w in words if _pattern(w).search(text)}


def scan_folder(folder: Path, words: set[str]) -> dict[str, set[str]]:
    hits = {}
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        found = scan_text(path.read_text(errors="replace"), words)
        if found:
            hits[str(path.relative_to(folder))] = found
    return hits
