"""The held-out guard: no held-out variant may be selected or even read.

Two checks:
1. While the catalog loads, a Python audit hook refuses to open any file whose
   path looks held out (``faults/heldout/...``), following symlinks. The flag is
   process-wide, so loaders that read in worker threads are covered too. Every
   refused open is also recorded, so a loader that swallows the exception still
   fails the load.
2. Every loaded variant must have ``split == "train"``; anything else aborts.

``ensure_train`` repeats check 2 just before a variant is injected.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from .config import HELDOUT_PATH_PATTERN
from .models import Variant

TRAIN_SPLIT = "train"

_state_lock = threading.Lock()
_active_guards = 0
_violations: list[str] = []
_hook_installed = False


class HeldOutAccessError(RuntimeError):
    """Something tried to read a held-out file or select a held-out variant.

    Deliberately not an OSError, so ``except OSError`` in a loader does not hide it.
    """


def is_heldout_path(path: str) -> bool:
    candidates = {os.path.abspath(path), os.path.realpath(path)}
    return any(HELDOUT_PATH_PATTERN.search(p) for p in candidates)


def _path_of(arg: Any) -> str | None:
    if isinstance(arg, int):  # a raw file descriptor; nothing to check
        return None
    try:
        return os.fsdecode(arg)
    except TypeError:
        return None


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if event != "open" or not _active_guards or not args:
        return
    path = _path_of(args[0])
    if path is not None and is_heldout_path(path):
        with _state_lock:
            _violations.append(path)
        raise HeldOutAccessError(f"held-out file opened while loading train variants: {path}")


def _install_hook_once() -> None:
    global _hook_installed
    with _state_lock:
        if not _hook_installed:
            sys.addaudithook(_audit_hook)  # cannot be removed; inert while no guard is active
            _hook_installed = True


@contextmanager
def forbid_heldout_reads() -> Iterator[list[str]]:
    """Refuse held-out opens in every thread until the block exits.

    Yields the list of refused paths seen during the block.
    """
    global _active_guards
    _install_hook_once()
    with _state_lock:
        _active_guards += 1
        start = len(_violations)
    seen: list[str] = []
    try:
        yield seen
    finally:
        with _state_lock:
            seen.extend(_violations[start:])
            _active_guards -= 1
            if not _active_guards:
                _violations.clear()


def ensure_train(variant: Variant) -> Variant:
    if variant.split != TRAIN_SPLIT:
        raise HeldOutAccessError(
            f"variant {variant.variant_id} has split={variant.split!r}; "
            "only train variants may be used"
        )
    return variant


def select_train_variants(load: Callable[[], Sequence[Variant]]) -> tuple[Variant, ...]:
    """Load the catalog under the guard and return only train variants, or raise."""
    with forbid_heldout_reads() as refused:
        variants = tuple(load())
    if refused:
        raise HeldOutAccessError(
            f"the loader tried to open held-out files (and carried on): {sorted(set(refused))}"
        )
    bad = [v.variant_id for v in variants if v.split != TRAIN_SPLIT]
    if bad:
        raise HeldOutAccessError(f"loader returned non-train variants: {', '.join(sorted(bad))}")
    ids = [v.variant_id for v in variants]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate variant ids in the train catalog")
    return variants
