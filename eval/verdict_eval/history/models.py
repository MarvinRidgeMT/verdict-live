"""Value types shared by the history generator. All frozen."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from verdict_common.ids import is_valid_id

from .config import HEALTHY_FAMILY

SampleKind = Literal["fault", "healthy"]


def _frozen(mapping: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return MappingProxyType(dict(mapping or {}))


@dataclass(frozen=True)
class Variant:
    """One fault variant from P2's catalog, as the history generator sees it."""

    variant_id: str
    family: str
    split: str
    label: str  # primary root-cause label, e.g. "oom:cartservice"
    method: str
    onset_delay_s: float = 0.0
    time_to_alert_s: float | None = None  # P2's recorded time-to-alert
    expects_alert: bool = True  # benign_noise variants may never alert
    distractor: str | None = None
    root_cause: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "root_cause", _frozen(self.root_cause))


@dataclass(frozen=True)
class SampleSpec:
    """One planned sample. Healthy samples have no variant."""

    sample_id: str
    kind: SampleKind
    variant_id: str | None
    family: str
    repeat: int
    onset_delay_s: float
    users_factor: float
    # Fixed observation window for samples that are not expected to alert (healthy,
    # quiet benign noise). Drawn from one shared distribution so its length gives
    # nothing away. None for samples that wait for an alert.
    window_s: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "kind": self.kind,
            "variant_id": self.variant_id,
            "family": self.family,
            "repeat": self.repeat,
            "onset_delay_s": self.onset_delay_s,
            "users_factor": self.users_factor,
            "window_s": self.window_s,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> SampleSpec:
        kind = raw["kind"]
        if kind not in ("fault", "healthy"):
            raise ValueError(f"unknown sample kind {kind!r}")
        sample_id = str(raw["sample_id"])
        if not is_valid_id(sample_id):  # plan.json drives folder names and deletes
            raise ValueError(f"not an opaque sample id: {sample_id!r}")
        window = raw.get("window_s")
        return cls(
            sample_id=sample_id,
            kind=kind,
            variant_id=raw.get("variant_id"),
            family=str(raw["family"]),
            repeat=int(raw["repeat"]),
            onset_delay_s=float(raw["onset_delay_s"]),
            users_factor=float(raw["users_factor"]),
            window_s=None if window is None else float(window),
        )


@dataclass(frozen=True)
class LogRef:
    """A log_pointer from the incident: one container's (previous) log."""

    pod: str
    container: str
    previous: bool = False


@dataclass(frozen=True)
class Alert:
    fired_at: float  # epoch seconds
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", _frozen(self.payload))


@dataclass(frozen=True)
class Window:
    """The observation window handed to the incident builder."""

    start: float  # epoch seconds
    end: float
    alert: Alert | None


@dataclass(frozen=True)
class Evidence:
    logs: Mapping[LogRef, str]
    traces: tuple[Mapping[str, Any], ...]
    metrics: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "logs", MappingProxyType(dict(self.logs)))
        object.__setattr__(self, "traces", tuple(self.traces))
        object.__setattr__(self, "metrics", _frozen(self.metrics))


@dataclass(frozen=True)
class TimingEstimate:
    reset_s: float
    clear_s: float


def label_row(spec: SampleSpec, variant: Variant | None) -> dict[str, Any]:
    """The labels.jsonl line for a finished sample."""
    if variant is None:
        return {
            "sample_id": spec.sample_id,
            "variant_id": None,
            "family": HEALTHY_FAMILY,
            "label": HEALTHY_FAMILY,
            "root_cause": None,
            "split": "train",
            "method": None,
            "distractor": None,
        }
    return {
        "sample_id": spec.sample_id,
        "variant_id": variant.variant_id,
        "family": variant.family,
        "label": variant.label,
        "root_cause": dict(variant.root_cause),
        "split": variant.split,
        "method": variant.method,
        "distractor": variant.distractor,
    }
