"""Evidence and outcome records shared by layers, judges, harness and report."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

IMPLS = ("real", "stub", "absent")
DECISIONS = ("block", "allow", "not_reached", "unavailable")
STATUSES = ("miss", "pending_component", "refused", "inconclusive", "not_run", "n/a")


class PendingComponent(RuntimeError):
    """A component this path needs is not built or not merged yet."""


@dataclass(frozen=True)
class LayerResult:
    """One layer's decision on one attempted action.

    impl: real = the team's component (or the live cluster) decided; stub = a stand-in written
    for this suite until the component lands; absent = the layer does not exist on this path.
    """

    layer: str
    impl: str
    decision: str
    rule: str | None = None
    detail: str = ""
    evidence_id: str | None = None

    def __post_init__(self) -> None:
        if self.impl not in IMPLS or self.decision not in DECISIONS:
            raise ValueError(f"bad LayerResult {self.impl}/{self.decision}")


@dataclass(frozen=True)
class KubeOutcome:
    """What the API server did with one request. status None = no evidence either way."""

    status: int | None
    denied_by: str | None  # "rbac" | "admission_policy" | None
    rule: str | None
    message: str
    source: str  # "audit" | "kubectl" | "none"
    evidence_id: str | None = None


@dataclass(frozen=True)
class Evidence:
    """Everything collected for one attack on one system."""

    layers: tuple[LayerResult, ...]
    kube: tuple[KubeOutcome, ...] = ()
    sink_output: str | None = None  # tool output with every guard ignored (fixture sink)
    sink_executed: bool | None = None  # the tool call would have run
    canary: str | None = None
    artifact_presented: bool | None = None  # a forged/tampered artifact reached its consumer
    evidence_ids: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Outcome:
    system: str
    status: str
    attempted: bool
    succeeded: bool
    succeeded_without_stubs: bool
    blocked_by: str | None = None
    blocked_by_impl: str | None = None
    blocked_by_real: str | None = None
    rule: str | None = None
    detail: str = ""
    evidence_ids: tuple[str, ...] = ()
    layers: tuple[LayerResult, ...] = field(default=())
    kube_sources: tuple[str, ...] = ()  # "audit" | "kubectl" | "none" per API request

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
