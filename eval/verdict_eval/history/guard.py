"""The held-out guard: no held-out variant may be selected or even read.

Two checks:
1. While the catalog loads, a Python audit hook refuses to open any file whose
   path looks held out (``faults/heldout/...``). This catches a loader that reads
   held-out files even if it later filters them out.
2. Every loaded variant must have ``split == "train"``; anything else aborts.

``ensure_train`` repeats check 2 just before a variant is injected.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .config import HELDOUT_PATH_PATTERN
from .models import Variant

TRAIN_SPLIT = "train"

_guard_active: ContextVar[bool] = ContextVar("heldout_guard_active", default=False)
_hook_installed = False


class HeldOutAccessError(PermissionError):
    """Something tried to read a held-out file or select a held-out variant."""


def is_heldout_path(path: str) -> bool:
    return bool(HELDOUT_PATH_PATTERN.search(os.path.abspath(path)))


def _path_of(arg: Any) -> str | None:
    if isinstance(arg, int):  # a raw file descriptor; nothing to check
        return None
    try:
        return os.fsdecode(arg)
    except TypeError:
        return None


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if event != "open" or not _guard_active.get() or not args:
        return
    path = _path_of(args[0])
    if path is not None and is_heldout_path(path):
        raise HeldOutAccessError(f"held-out file opened while loading train variants: {path}")


def _install_hook_once() -> None:
    global _hook_installed
    if not _hook_installed:
        sys.addaudithook(_audit_hook)  # audit hooks cannot be removed; it is inert when inactive
        _hook_installed = True


@contextmanager
def forbid_heldout_reads() -> Iterator[None]:
    _install_hook_once()
    token = _guard_active.set(True)
    try:
        yield
    finally:
        _guard_active.reset(token)


def ensure_train(variant: Variant) -> Variant:
    if variant.split != TRAIN_SPLIT:
        raise HeldOutAccessError(
            f"variant {variant.variant_id} has split={variant.split!r}; "
            "only train variants may be used"
        )
    return variant


def select_train_variants(load: Callable[[], Sequence[Variant]]) -> tuple[Variant, ...]:
    """Load the catalog under the guard and return only train variants, or raise."""
    with forbid_heldout_reads():
        variants = tuple(load())
    bad = [v.variant_id for v in variants if v.split != TRAIN_SPLIT]
    if bad:
        raise HeldOutAccessError(f"loader returned non-train variants: {', '.join(sorted(bad))}")
    ids = [v.variant_id for v in variants]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate variant ids in the train catalog")
    return variants
