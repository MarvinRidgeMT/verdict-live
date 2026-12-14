"""Held-out sets: v1 (pre-registered Dec 3, revealed Dec 6) and v2 (new variants, eval v2).

`HELDOUT_SET=v2` (environment; `make ... HELDOUT_SET=v2` exports it) points every held-out
command at the second set without touching v1: its own private dir, hash file,
pre-registration, lock file and results folder. Unset or `v1` behaves exactly as before.

`VERDICT_HELDOUT_DIR` overrides the private dir of the selected set (for example a folder
outside the repo while drafting); `make reveal-heldout` still needs the files in place.

scripts/guards/guardlib.py and verdict_demo/config.py keep their own copies of the paths they
need (they must run without this package); tests/test_heldout_sets.py checks the three agree.
Stdlib only.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

SET_ENV = "HELDOUT_SET"
DIR_ENV = "VERDICT_HELDOUT_DIR"
DEFAULT = "v1"


@dataclass(frozen=True)
class HeldoutSet:
    name: str
    dir: str  # repo-relative private dir: specs at the top, ground truth in ground_truth/
    hash_file: str  # repo-relative, committed at pre-registration
    prereg: str  # repo-relative pre-registration document
    lock: str  # repo-relative prereg lock (verdict_eval prereg-lock)
    results: str  # repo-relative results folder (`make results` output)
    reveal_not_before: date  # `make reveal-heldout` refuses earlier (UTC)

    @property
    def marker(self) -> str:
        return f"{self.dir}/REVEALED"

    @property
    def dir_name(self) -> str:
        return Path(self.dir).name

    @property
    def is_default(self) -> bool:
        return self.name == DEFAULT


SETS: dict[str, HeldoutSet] = {
    "v1": HeldoutSet(
        name="v1",
        dir="faults/heldout",
        hash_file="faults/heldout.sha256",
        prereg="eval/verdict_eval/PREREGISTRATION.md",
        lock="eval/verdict_eval/prereg.lock.json",
        results="results",
        reveal_not_before=date(2026, 12, 3),
    ),
    "v2": HeldoutSet(
        name="v2",
        dir="faults/heldout-v2",
        hash_file="faults/heldout-v2.sha256",
        prereg="eval/verdict_eval/PREREGISTRATION-v2.md",
        lock="eval/verdict_eval/prereg-v2.lock.json",
        results="results/v2",
        # Runs start on the frozen main (code freeze Dec 16 23:59 ET); reveal after the runs.
        reveal_not_before=date(2026, 12, 17),
    ),
}


class UnknownSetError(ValueError):
    pass


def get(name: str | None = None, env: Mapping[str, str] | None = None) -> HeldoutSet:
    """The named set, else $HELDOUT_SET, else v1."""
    env = os.environ if env is None else env
    key = (name or env.get(SET_ENV) or DEFAULT).strip()
    if key not in SETS:
        raise UnknownSetError(f"{SET_ENV}={key!r}: known sets are {sorted(SETS)}")
    return SETS[key]


def private_dir(hs: HeldoutSet, repo_root: Path, env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get(DIR_ENV)
    return Path(override).expanduser().resolve() if override else repo_root / hs.dir


def dir_names() -> frozenset[str]:
    """Folder names of every set's private dir (code hashing skips them)."""
    return frozenset(hs.dir_name for hs in SETS.values())
