"""Fault vocabulary: words that must never reach the cluster, Git, incident.json or run folders.

Other sessions (incident builder, history collector, leakage audit) import `find_leaks` so every
leak test in the project uses the same word list.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# Short words are matched as whole tokens (so "room" does not match "oom", "latest" does not
# match "test"); long, distinctive words are matched as substrings.
TOKEN_WORDS = (
    "oom",
    "test",
    "tests",
    "testing",
    "break",
    "broken",
    "breaking",
    "fault",
    "faults",
    "faulty",
    "chaos",
    "inject",
    "injected",
    "injection",
    "injector",
    "heldout",
    "held-out",
    "ground",
    "truth",
    "variant",
    "verdict-fault",
)
# "fault" is token-only: as a substring it would flag "default".
SUBSTRING_WORDS = ("heldout", "inject", "chaos", "groundtruth", "ground_truth")

FAMILY_NAMES = (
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
)

# Upstream Online Boutique identifiers that legitimately contain a vocabulary word. They are part
# of the application itself (see productcatalogservice/server.go), not something we added.
UPSTREAM_ALLOWLIST = ("EXTRA_LATENCY",)

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_SPLIT.split(text.lower()) if t}


def _strip_allowlisted(text: str) -> str:
    for allowed in UPSTREAM_ALLOWLIST:
        text = text.replace(allowed, " ")
    return text


def find_leaks(text: str, extra_terms: Iterable[str] = ()) -> list[str]:
    """Return every forbidden word or term found in `text` (empty list means clean).

    `extra_terms` are matched as case-insensitive substrings; pass variant ids and cause labels.
    Family names are matched both as whole snake_case strings and as single tokens
    (e.g. "latency"), except inside upstream identifiers in UPSTREAM_ALLOWLIST.
    """
    cleaned = _strip_allowlisted(text)
    lowered = cleaned.lower()
    tokens = _tokens(cleaned)
    hits: set[str] = set()
    hits.update(w for w in TOKEN_WORDS if w in tokens)
    hits.update(w for w in SUBSTRING_WORDS if w in lowered)
    for fam in FAMILY_NAMES:
        if ("_" in fam and fam in lowered) or ("_" not in fam and fam in tokens):
            hits.add(fam)
    for term in extra_terms:
        if term and term.lower() in lowered:
            hits.add(term)
    return sorted(hits)
