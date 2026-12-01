"""Per-label model thresholds from calibration (eval/verdict_eval/guard_calibrate.py).

Thresholds are calibrated together with the deterministic rules (a label fires on rule OR
score), so the file records the rules version it was calibrated against and refuses to load if
guard/rules.py has changed since: the gate then fails closed until someone re-runs
`make guard-calibrate`. The version is a hash of model + rules version + thresholds, so a
verdict's `threshold_version` names exactly what it was decided with, and a hand-edited file
without a matching version refuses to load.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from guard.policy import label_names

HERE = Path(__file__).resolve().parent
DEFAULT_PATH = HERE / "thresholds.json"
RULES_PATH = HERE / "rules.py"
_VERSION_HEX = 12


@cache
def rules_version() -> str:
    """sha256 of guard/rules.py, first 12 hex characters."""
    return hashlib.sha256(RULES_PATH.read_bytes()).hexdigest()[:_VERSION_HEX]


def thresholds_version(model: str, by_label: dict[str, float], rules: str) -> str:
    canonical = json.dumps({"model": model, "by_label": by_label, "rules": rules}, sort_keys=True)
    return "thr-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_VERSION_HEX]


def _validate(by_label: dict[str, float]) -> None:
    expected = set(label_names())
    if set(by_label) != expected:
        raise ValueError(
            f"thresholds must cover exactly {sorted(expected)}, got {sorted(by_label)}"
        )
    for name, value in by_label.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"threshold for {name} must be a number, got {value!r}")
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"threshold for {name} must be in [0, 1], got {value!r}")


@dataclass(frozen=True)
class Thresholds:
    version: str
    model: str
    rules_version: str
    by_label: MappingProxyType[str, float]

    @classmethod
    def build(cls, model: str, by_label: dict[str, float], rules: str | None = None) -> Thresholds:
        _validate(by_label)
        rules = rules if rules is not None else rules_version()
        clean = {name: float(by_label[name]) for name in label_names()}
        version = thresholds_version(model, clean, rules)
        return cls(version, model, rules, MappingProxyType(clean))

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "model": self.model,
            "rules_version": self.rules_version,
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
    """Load and check a thresholds file. ValueError if it is stale, edited or for another model."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if model is not None and data.get("model") != model:
        raise ValueError(f"thresholds are for model {data.get('model')!r}, not {model!r}")
    if data.get("rules_version") != rules_version():
        raise ValueError("guard/rules.py changed since calibration: run `make guard-calibrate`")
    thresholds = Thresholds.build(data["model"], data["by_label"])
    if data.get("version") != thresholds.version:
        raise ValueError("thresholds file version does not match its contents (edited by hand?)")
    return thresholds
