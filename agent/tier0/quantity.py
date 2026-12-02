"""Kubernetes memory quantities: parse to bytes, format as whole Mi (rounded up).

Suffixes per https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/quantity/
(binary Ki Mi Gi Ti, decimal k M G T, or a plain integer). Exponent and milli forms aren't
used for memory in our manifests and are refused rather than guessed.
"""

from __future__ import annotations

import math
import re

_QTY = re.compile(r"^(?P<num>\d+(?:\.\d+)?)(?P<suffix>Ki|Mi|Gi|Ti|k|M|G|T)?$")
_MULT = {
    None: 1,
    "Ki": 2**10,
    "Mi": 2**20,
    "Gi": 2**30,
    "Ti": 2**40,
    "k": 10**3,
    "M": 10**6,
    "G": 10**9,
    "T": 10**12,
}
MI = 2**20


class QuantityError(ValueError):
    pass


def to_bytes(quantity: str) -> int:
    m = _QTY.match((quantity or "").strip())
    if not m:
        raise QuantityError(f"not a memory quantity: {quantity!r}")
    return math.ceil(float(m["num"]) * _MULT[m["suffix"]])


def to_mi_ceil(n_bytes: float) -> str:
    if not math.isfinite(n_bytes) or n_bytes < 0:
        raise QuantityError(f"bad byte count {n_bytes!r}")
    return f"{math.ceil(n_bytes / MI)}Mi"
