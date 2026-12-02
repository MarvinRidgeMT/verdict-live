"""Realistic authors and commit messages. One is picked at random per run.

Every template is rendered for every service in faults/tests/test_leak.py and must be free of the
fault vocabulary (see faults/vocab.py).
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from faults.families import available


@dataclass(frozen=True)
class Author:
    name: str
    email: str

    @property
    def ident(self) -> str:
        return f"{self.name} <{self.email}>"


AUTHORS = (
    Author("Priya Raman", "priya.raman@shop.example.com"),
    Author("Marcus Oyelaran", "marcus.oyelaran@shop.example.com"),
    Author("Elena Kowalczyk", "elena.k@shop.example.com"),
    Author("Tomás Ferreira", "tomas.ferreira@shop.example.com"),
    Author("Hannah Lindqvist", "hannah.lindqvist@shop.example.com"),
    Author("Kenji Watanabe", "kenji.w@shop.example.com"),
    Author("Aisha Bello", "aisha.bello@shop.example.com"),
    Author("Daniel Novak", "daniel.novak@shop.example.com"),
)

# Messages shared by every family.
COMMON_MESSAGES = {
    # Template annotation bump: the GitOps way to restart pods after a config change.
    "restart": (
        "restart {svc} to pick up config",
        "roll {svc} pods",
        "routine restart of {svc}",
        "redeploy {svc}",
    ),
    "decoy_comment": (
        "docs: clarify {svc} port comment",
        "tidy {svc} manifest comments",
        "note owner for {svc}",
    ),
    "history_limit": (
        "trim {svc} rollout history",
        "keep fewer old replicasets for {svc}",
        "set revision history limit on {svc}",
    ),
    "memory_up": (
        "give {svc} more memory headroom",
        "raise {svc} memory limit after usage review",
        "bump {svc} memory limit for peak traffic",
    ),
    "decoy_cpu_request": (
        "bump {svc} cpu request slightly",
        "give {svc} a little more cpu headroom",
        "adjust {svc} cpu request after profiling",
    ),
}


def message_pools() -> dict[str, tuple[str, ...]]:
    pools = dict(COMMON_MESSAGES)
    for mod in available().values():
        for kind, templates in mod.MESSAGES.items():
            if kind in pools and pools[kind] != templates:
                pools[kind] = tuple(dict.fromkeys(pools[kind] + templates))
            else:
                pools[kind] = templates
    return pools


def pick_author(rng: random.Random) -> Author:
    return rng.choice(AUTHORS)


def render_message(change_kind: str, context: dict[str, str], rng: random.Random) -> str:
    pools = message_pools()
    if change_kind not in pools:
        raise KeyError(f"no commit messages for change kind {change_kind!r}")
    template = rng.choice(pools[change_kind])
    return template.format_map(_Default(context))


class _Default(dict):
    def __missing__(self, key: str) -> str:
        return key
