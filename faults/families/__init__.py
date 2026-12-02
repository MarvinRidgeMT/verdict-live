"""Family registry. Each family lives in its own module; see `_common.py` for the interface."""

from __future__ import annotations

import importlib
from types import ModuleType

FAMILY_IDS = (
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

_REQUIRED = ("LABELS", "MESSAGES", "cause_label", "check_params", "plan")


def family(name: str) -> ModuleType:
    if name not in FAMILY_IDS:
        raise KeyError(f"unknown family {name!r}")
    mod = importlib.import_module(f"faults.families.{name}")
    missing = [attr for attr in _REQUIRED if not hasattr(mod, attr)]
    if missing:
        raise TypeError(f"family module {name} is missing {missing}")
    return mod


def available() -> dict[str, ModuleType]:
    """Families whose module exists (all ten once the suite is complete)."""
    out = {}
    for name in FAMILY_IDS:
        try:
            out[name] = family(name)
        except ModuleNotFoundError:
            continue
    return out
