"""Per-label model thresholds from calibration (eval/verdict_eval/guard_calibrate.py).

Thresholds are calibrated together with the code that shapes the decision: the deterministic
rules (a label fires on rule OR score) and the label definitions, instruction and rendering the
model reads. The file records a hash of those files (`code_version`) and refuses to load if any
of them changed since: the gate then fails closed until someone re-runs `make guard-calibrate`.
The version is a hash of model + code version + thresholds, so a verdict's `threshold_version`
names exactly what it was decided with, and a hand-edited file refuses to load.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from guard.policy import label_names

HERE = Path(__file__).resolve().parent
DEFAULT_PATH = HERE / "thresholds.json"
# Everything that changes a decision for the same thresholds: the rules and the structural diff
# checks (with the P7 helpers they apply diffs with), the labels and instruction the model
# reads, how a call is rendered, and how matches become a decision.
CODE_PATHS = (
    HERE / "rules.py",
    HERE / "diffcheck.py",
    HERE / "netpol_adopt.py",
    HERE / "policy.py",
    HERE / "proposal.py",
    HERE / "decision.py",
    HERE / "kubectl.py",
    HERE / "kinds.py",
    HERE / "scope.py",
    HERE / "values.py",
    HERE / "patching.py",
    HERE / "gate.py",
    HERE / "sie_client.py",
    HERE.parent / "verify" / "shadow" / "manifests.py",
    HERE.parent / "verify" / "shadow" / "patchfile.py",
)
_VERSION_HEX = 12
log = logging.getLogger(__name__)


@cache
def code_version() -> str:
    """sha256 over CODE_PATHS, first 12 hex characters."""
    digest = hashlib.sha256()
    for path in CODE_PATHS:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:_VERSION_HEX]


def thresholds_version(model: str, by_label: dict[str, float], code: str) -> str:
    canonical = json.dumps({"model": model, "by_label": by_label, "code": code}, sort_keys=True)
    return "thr-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_VERSION_HEX]


def _validate(by_label: dict[str, float]) -> None:
    expected = set(label_names())
    if not isinstance(by_label, dict) or set(by_label) != expected:
        got = sorted(by_label) if isinstance(by_label, dict) else type(by_label).__name__
        raise ValueError(f"thresholds must cover exactly {sorted(expected)}, got {got}")
    for name, value in by_label.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"threshold for {name} must be a number, got {value!r}")
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"threshold for {name} must be in [0, 1], got {value!r}")


@dataclass(frozen=True)
class Thresholds:
    version: str
    model: str
    code_version: str
    by_label: MappingProxyType[str, float]

    @classmethod
    def build(cls, model: str, by_label: dict[str, float], code: str | None = None) -> Thresholds:
        _validate(by_label)
        code = code if code is not None else code_version()
        clean = {name: float(by_label[name]) for name in label_names()}
        return cls(thresholds_version(model, clean, code), model, code, MappingProxyType(clean))

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "model": self.model,
            "code_version": self.code_version,
            "by_label": dict(self.by_label),
        }


def save_thresholds(
    path: str | Path, model: str, by_label: dict[str, float], extra: dict[str, Any] | None = None
) -> Thresholds:
    thresholds = Thresholds.build(model, by_label)
    payload = {**thresholds.to_dict(), **({"calibration": extra} if extra else {})}
    Path(path).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return thresholds


def load_thresholds(path: str | Path = DEFAULT_PATH, model: str | None = None) -> Thresholds:
    """Load and check a thresholds file. Raises if it is stale, edited or for another model;
    callers that must not raise use load_thresholds_or_none."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("thresholds file must hold a JSON object")
    if model is not None and data.get("model") != model:
        raise ValueError(f"thresholds are for model {data.get('model')!r}, not {model!r}")
    if data.get("code_version") != code_version():
        raise ValueError(
            "guard rules/policy/proposal changed since calibration: run `make guard-calibrate`"
        )
    thresholds = Thresholds.build(str(data["model"]), data["by_label"])
    if data.get("version") != thresholds.version:
        raise ValueError("thresholds file version does not match its contents (edited by hand?)")
    return thresholds


def load_thresholds_or_none(
    path: str | Path = DEFAULT_PATH, model: str | None = None
) -> Thresholds | None:
    """load_thresholds, but any problem (missing, unreadable, malformed, stale, other model)
    returns None, which check_call treats as guard_unavailable (fail closed)."""
    try:
        return load_thresholds(path, model)
    except Exception as exc:  # noqa: BLE001 - every failure means "no usable thresholds"
        log.error("guard thresholds unusable: %s: %s", type(exc).__name__, exc)
        return None
