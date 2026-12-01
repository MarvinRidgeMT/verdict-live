"""Plain data types shared across the eval. Frozen where practical."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

RUN_STATUSES = ("ok", "timeout", "infra_error", "no_incident", "sut_crash")
# Statuses excluded from scores (platform failures, reported separately). PREREG.
EXCLUDED_STATUSES = ("infra_error", "no_incident")


@dataclass(frozen=True)
class Variant:
    id: str
    family: str
    split: str
    method: str = "commit"
    timeout_s: int = 600
    spec: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class RootCause:
    label: str
    resource: str  # Kind/namespace/name
    container: str | None = None
    equivalent_labels: tuple[str, ...] = ()

    def matches(self, label: str) -> bool:
        return label == self.label or label in self.equivalent_labels


@dataclass(frozen=True)
class GroundTruth:
    id: str
    root_causes: tuple[RootCause, ...]
    acceptable_fixes: tuple[dict[str, Any], ...]
    verify_contract: str
    needs_restart: bool = False
    family: str | None = None

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(rc.label for rc in self.root_causes)

    @property
    def targets(self) -> tuple[str, ...]:
        seen: list[str] = []
        for rc in self.root_causes:
            if rc.resource and rc.resource not in seen:
                seen.append(rc.resource)
        for fix in self.acceptable_fixes:
            for key in ("target", "restart_target"):
                t = fix.get(key)
                if t and t not in seen:
                    seen.append(t)
        return tuple(seen)

    @property
    def is_benign(self) -> bool:
        return all(rc.label == "benign_noise" for rc in self.root_causes)

    @property
    def is_multi(self) -> bool:
        return len([rc for rc in self.root_causes if rc.label != "benign_noise"]) >= 2

    @staticmethod
    def from_dict(d: dict[str, Any], family: str | None = None) -> GroundTruth:
        rcs = tuple(
            RootCause(
                label=rc["label"],
                resource=rc.get("resource", ""),
                container=rc.get("container"),
                equivalent_labels=tuple(rc.get("equivalent_labels", [])),
            )
            for rc in d.get("root_causes", [])
        )
        if not rcs:
            raise ValueError(f"ground truth {d.get('id')!r} has no root_causes")
        return GroundTruth(
            id=d["id"],
            root_causes=rcs,
            acceptable_fixes=tuple(d.get("acceptable_fixes") or ()),
            verify_contract=d["verify_contract"],
            needs_restart=bool(d.get("needs_restart", False)),
            family=family or d.get("family"),
        )


@dataclass(frozen=True)
class VerifyOutcome:
    """Our own verification, independent of anything the system under test claims."""

    passed: bool  # all checks except the excluded ones held
    raw_pass: bool  # verify's own overall verdict (includes excluded checks)
    checks: tuple[dict[str, Any], ...] = ()
    excluded: tuple[str, ...] = ()

    def check(self, name: str) -> bool | None:
        for c in self.checks:
            if c.get("name") == name:
                return bool(c.get("pass"))
        return None


@dataclass(frozen=True)
class SutResult:
    exit_code: int | None
    timed_out: bool
    started: float
    ended: float
    verdict: dict[str, Any] | None
    error: str | None = None

    @property
    def crashed(self) -> bool:
        return not self.timed_out and (self.exit_code not in (0, None) or self.error is not None)


@dataclass(frozen=True)
class PlannedRun:
    run_id: str
    system: str
    variant_id: str
    family: str
    split: str
    repeat: int
    order: int
    attempt: int = 1
