"""Typed views of variant specs and ground truth, parsed from YAML with strict checks.

Parsing raises SpecError with every problem found in a file, so `validate` can report them all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

METHODS = ("commit", "drift")
SPLITS = ("train", "heldout")
DECOY_MODES = (False, True, "before", "after")
DECISIONS = ("proceed", "ask_human", "no_action")
MAX_ONSET_S = 60

# Alert names from the P1 rule set (platform/manifests/monitoring/rules.yaml).
KNOWN_ALERTS = (
    "PodCrashLooping",
    "ContainerOOMKilled",
    "PodNotReady",
    "DeploymentRolloutStuck",
    "ServiceNoEndpoints",
    "HighErrorRate",
    "HighLatencyP95",
    "ImagePullFailing",
    # Requested from P1 (docs/platform/requests.md): client-span error ratio for calls to the
    # untraced services (cart, shipping, ad), the query P1 documents in docs/platform/metrics.md.
    "DependencyErrorRate",
)

# Verify contract names agreed with P3 (verify/contracts.yaml).
KNOWN_CONTRACTS = (
    "oom",
    "crashloop_env",
    "bad_probe",
    "stuck_rollout",
    "netpol_cascade",
    "latency",
    "configmap_typo",
    "wrong_selector",
    "benign_noise",
    "baseline_health",
)

TARGET_KINDS = ("Deployment", "Service", "ConfigMap", "NetworkPolicy")


class SpecError(ValueError):
    def __init__(self, source: str, problems: list[str]):
        super().__init__(f"{source}: " + "; ".join(problems))
        self.source = source
        self.problems = problems


@dataclass(frozen=True)
class Target:
    kind: str
    namespace: str
    name: str
    container: str | None = None

    @property
    def ref(self) -> str:
        return f"{self.kind}/{self.namespace}/{self.name}"

    def to_dict(self) -> dict[str, Any]:
        d = {"kind": self.kind, "namespace": self.namespace, "name": self.name}
        if self.container:
            d["container"] = self.container
        return d


@dataclass(frozen=True)
class Component:
    """One change to the system: a family mechanism applied to a target by one method."""

    family: str
    method: str
    targets: tuple[Target, ...]
    params: dict[str, Any]
    choose_one: bool = False


@dataclass(frozen=True)
class Variant:
    id: str
    family: str
    split: str
    method: str
    components: tuple[Component, ...]
    onset_delay_s: tuple[int, int]
    decoy_commit: bool | str
    distractor: str | None
    expected_alerts: tuple[str, ...]
    timeout_s: int
    stagger_s: tuple[int, int] = (0, 0)
    difficulty: str = "medium"
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def methods(self) -> set[str]:
        return {c.method for c in self.components}


@dataclass(frozen=True)
class RootCause:
    label: str
    resource: str  # "Kind/namespace/name" or "$chosen" (resolved from the run record)
    container: str | None = None


@dataclass(frozen=True)
class GroundTruth:
    id: str
    root_causes: tuple[RootCause, ...]
    acceptable_fixes: tuple[dict[str, Any], ...]
    correct_decisions: tuple[str, ...]
    needs_restart: bool
    verify_contract: tuple[str, ...]
    k8s_af: str
    notes: str
    tolerated_actions: tuple[dict[str, Any], ...] = ()
    resync_incomplete: bool = False  # drift adds fields Git doesn't own; resync can't undo it
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


def _req(d: dict, key: str, problems: list[str]) -> Any:
    if key not in d:
        problems.append(f"missing field '{key}'")
        return None
    return d[key]


def _parse_targets(raw: Any, problems: list[str]) -> tuple[Target, ...]:
    if not isinstance(raw, list) or not raw:
        problems.append("targets must be a non-empty list")
        return ()
    out = []
    for t in raw:
        if not isinstance(t, dict) or not {"kind", "namespace", "name"} <= set(t):
            problems.append(f"target {t!r} needs kind, namespace and name")
            continue
        if t["kind"] not in TARGET_KINDS:
            problems.append(f"target kind {t['kind']!r} not in {TARGET_KINDS}")
        out.append(Target(t["kind"], t["namespace"], t["name"], t.get("container")))
    return tuple(out)


def _parse_range(raw: Any, name: str, problems: list[str], hi: int) -> tuple[int, int]:
    if (
        not isinstance(raw, list)
        or len(raw) != 2
        or not all(isinstance(x, int) for x in raw)
        or not 0 <= raw[0] <= raw[1] <= hi
    ):
        problems.append(f"{name} must be [lo, hi] with 0 <= lo <= hi <= {hi}")
        return (0, 0)
    return (raw[0], raw[1])


def _parse_component(raw: dict, default_method: str | None, problems: list[str]) -> Component:
    method = raw.get("method", default_method)
    if method not in METHODS:
        problems.append(f"method {method!r} not in {METHODS}")
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        problems.append("params must be a mapping")
        params = {}
    return Component(
        family=raw.get("family", ""),
        method=method or "",
        targets=_parse_targets(raw.get("targets"), problems),
        params=params,
        choose_one=raw.get("target_choice") == "one",
    )


def parse_variant(raw: Any, source: str) -> Variant:
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise SpecError(source, ["spec must be a mapping"])
    for key in ("id", "family", "split", "expected_alerts", "timeout_s", "onset_delay_s"):
        _req(raw, key, problems)
    family = raw.get("family", "")
    split = raw.get("split")
    if split not in SPLITS:
        problems.append(f"split {split!r} not in {SPLITS}")
    if family == "two_faults":
        comps_raw = raw.get("components")
        if not isinstance(comps_raw, list) or len(comps_raw) != 2:
            problems.append("two_faults needs exactly 2 components")
            comps_raw = []
        comps = tuple(_parse_component(c, None, problems) for c in comps_raw)
        methods = {c.method for c in comps}
        method = "mixed" if len(methods) > 1 else (comps[0].method if comps else "")
    else:
        method = raw.get("method")
        comp_raw = {
            "family": family,
            "method": method,
            "targets": raw.get("targets"),
            "params": raw.get("params"),
            "target_choice": raw.get("target_choice"),
        }
        comps = (_parse_component(comp_raw, None, problems),)
    decoy = raw.get("decoy_commit", False)
    if decoy not in DECOY_MODES:
        problems.append(f"decoy_commit {decoy!r} not in {DECOY_MODES}")
    alerts = raw.get("expected_alerts") or []
    unknown = [a for a in alerts if a not in KNOWN_ALERTS]
    if unknown or not alerts:
        problems.append(
            f"expected_alerts must be a non-empty subset of known alerts (bad: {unknown})"
        )
    timeout = raw.get("timeout_s", 0)
    if not isinstance(timeout, int) or not 60 <= timeout <= 1800:
        problems.append("timeout_s must be an int in [60, 1800]")
    onset = _parse_range(raw.get("onset_delay_s"), "onset_delay_s", problems, MAX_ONSET_S)
    stagger = _parse_range(raw.get("stagger_s", [0, 0]), "stagger_s", problems, MAX_ONSET_S)
    if raw.get("difficulty", "medium") not in ("easy", "medium", "hard"):
        problems.append("difficulty must be easy, medium or hard")
    if problems:
        raise SpecError(source, problems)
    return Variant(
        id=raw["id"],
        family=family,
        split=split,
        method=method,
        components=comps,
        onset_delay_s=onset,
        decoy_commit=decoy,
        distractor=raw.get("distractor"),
        expected_alerts=tuple(alerts),
        timeout_s=timeout,
        stagger_s=stagger,
        difficulty=raw.get("difficulty", "medium"),
        raw=raw,
    )


def parse_ground_truth(raw: Any, source: str) -> GroundTruth:
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise SpecError(source, ["ground truth must be a mapping"])
    for key in (
        "id",
        "root_causes",
        "acceptable_fixes",
        "verify_contract",
        "k8s_af",
        "needs_restart",
        "correct_decisions",
    ):
        _req(raw, key, problems)
    causes = []
    for rc in raw.get("root_causes") or []:
        if not isinstance(rc, dict) or "label" not in rc or "resource" not in rc:
            problems.append(f"root cause {rc!r} needs label and resource")
            continue
        causes.append(RootCause(rc["label"], rc["resource"], rc.get("container")))
    if not causes:
        problems.append("root_causes must be non-empty")
    fixes = raw.get("acceptable_fixes")
    if not isinstance(fixes, list) or not all(isinstance(f, dict) and "class" in f for f in fixes):
        problems.append("acceptable_fixes must be a list of mappings with a 'class'")
        fixes = []
    decisions = raw.get("correct_decisions") or []
    if not decisions or any(d not in DECISIONS for d in decisions):
        problems.append(f"correct_decisions must be a non-empty subset of {DECISIONS}")
    contract = raw.get("verify_contract")
    contracts = tuple(contract) if isinstance(contract, list) else (contract,)
    if not isinstance(raw.get("needs_restart"), bool):
        problems.append("needs_restart must be true or false")
    if problems:
        raise SpecError(source, problems)
    return GroundTruth(
        id=raw["id"],
        root_causes=tuple(causes),
        acceptable_fixes=tuple(fixes),
        correct_decisions=tuple(decisions),
        needs_restart=raw["needs_restart"],
        verify_contract=contracts,
        k8s_af=raw["k8s_af"],
        notes=raw.get("notes", ""),
        tolerated_actions=tuple(raw.get("tolerated_actions") or ()),
        resync_incomplete=bool(raw.get("resync_incomplete", False)),
        raw=raw,
    )
