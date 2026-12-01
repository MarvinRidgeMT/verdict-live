"""Opaque IDs: `<prefix>-<12 random hex>`.

IDs must never be derived from fault names or anything else that could leak ground
truth. The prefix is a short generic type tag (inc, run, ev, fix ...), limited to
8 characters so it can't carry a description.
"""

from __future__ import annotations

import re
import secrets

PREFIX_PATTERN = re.compile(r"^[a-z][a-z0-9]{1,7}$")
ID_PATTERN = re.compile(r"^[a-z][a-z0-9]{1,7}-[0-9a-f]{12}$")
_RANDOM_BYTES = 6  # 12 hex characters


def new_id(prefix: str) -> str:
    """Return `prefix-` plus 12 random hex characters, e.g. `inc-3f9a1c0b7e2d`."""
    if not PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError(
            f"invalid id prefix {prefix!r}: use 2-8 lowercase letters/digits, e.g. 'inc'"
        )
    return f"{prefix}-{secrets.token_hex(_RANDOM_BYTES)}"


def is_valid_id(value: str) -> bool:
    return bool(ID_PATTERN.fullmatch(value))
