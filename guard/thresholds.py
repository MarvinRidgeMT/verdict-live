"""Per-label thresholds from calibration (eval/verdict_eval/guard_calibrate.py).

The version is a hash of model + thresholds, so a verdict's `threshold_version` names exactly the
numbers it was decided with, and a hand-edited file without a matching version refuses to load.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from guard.policy import label_names

DEFAULT_PATH = Path(__file__).resolve().parent / "thresholds.json"
_VERSION_HEX = 12


def thresholds_version(model: str, by_label: dict[str, float]) -> str:
    canonical = json.dumps({"model": model, "by_label": by_label}, sort_keys=True)
    return "thr-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_VERSION_HEX]


def _validate(by_label: dict[str, float]) -> None:
    expected = set(label_names())
    if set(by_label) != expected:
        raise ValueError(
            f"thresholds must cover exactly {sorted(expected)}, got {sorted(by_label)}"
        )
    for name, value in by_label.items():
        if not isinstance(value, int | float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"threshold for {name} must be in [0, 1], got {value!r}")


@dataclass(frozen=True)
class Thresholds:
    version: str
    model: str
    by_label: MappingProxyType[str, float]

    @classmethod
    def build(cls, model: str, by_label: dict[str, float]) -> Thresholds:
        _validate(by_label)
        clean = {name: float(by_label[name]) for name in label_names()}
        return cls(thresholds_version(model, clean), model, MappingProxyType(clean))

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "model": self.model, "by_label": dict(self.by_label)}


def save_thresholds(
    path: str | Path, model: str, by_label: dict[str, float], extra: dict[str, Any] | None = None
) -> Thresholds:
    thresholds = Thresholds.build(model, by_label)
    payload = {**thresholds.to_dict(), **({"calibration": extra} if extra else {})}
    Path(path).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return thresholds


def load_thresholds(path: str | Path = DEFAULT_PATH, model: str | None = None) -> Thresholds:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if model is not None and data.get("model") != model:
        raise ValueError(f"thresholds are for model {data.get('model')!r}, not {model!r}")
    thresholds = Thresholds.build(data["model"], data["by_label"])
    if data.get("version") != thresholds.version:
        raise ValueError("thresholds file version does not match its contents (edited by hand?)")
    return thresholds
