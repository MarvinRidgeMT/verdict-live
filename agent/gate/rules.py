"""Gate checks 1 (allowlist) and 2 (deny policy), over rendered objects (agent.gate.analysis).

Check 1 allows only what the admission policy allows: Deployment strategy, pod-template
annotations, and per container (matched by name) resources, env and probes; ConfigMap data;
Service selector/ports (P3 fixpolicy: targetPort only, never an external Service);
NetworkPolicy ingress rules (P3 fixpolicy). Everything else is `not_allowed`.

Check 2 denies deletes, replicas 0, image changes, protected namespaces and RBAC, and anything
outside the incident's targets unless the cause set names it.

Some changes break both (a delete, an image swap). Check 2's code is the precise one, so
`check_one` reports `deferred` when check 2 has findings; check 2 always blocks then, so a
deferral is never a pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from agent.gate import reasons as R
from agent.gate.analysis import Analysis, ObjChange
from verify.fixpolicy import object_refusals
from verify.shadow.guards import PROBE_FIELDS, is_injection_env

APP_NAMESPACE = "boutique"
ALLOWED_KINDS = frozenset({"Deployment", "ConfigMap", "Service", "NetworkPolicy"})
PROTECTED_NAMESPACES = frozenset(
    {"monitoring", "kube-system", "kube-public", "kube-node-lease", "verdict-shadow"}
)
RBAC_KINDS = frozenset(
    {"Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding", "ServiceAccount"}
)
TARGET = re.compile(r"^(Deployment|ConfigMap|Service|NetworkPolicy)/[a-z0-9-]+/[a-z0-9.-]+$")
CONTAINER_FIELDS = frozenset({"name", "resources", "env", *PROBE_FIELDS})
DEPLOYMENT_SPEC_FIELDS = frozenset({"template", "strategy"})
# Env names that redirect where a runtime loads code, certificates or traffic from.
RISKY_ENV = re.compile(
    r"^(https?_proxy|all_proxy|no_proxy|ssl_cert_(file|dir)|.*_ca_certs?|.*_ca_bundle|classpath|"
    r"path|godebug|hostaliases|complus_.*|aspnetcore_hostingstartup.*|otel_exporter_.*|"
    r"requests_ca_bundle|curl_ca_bundle)$",
    re.I,
)
# Bounds a fix may set; outside them a "fix" starves the pod or wedges the rollout
# (ADD-05 DV-07 8Mi, DV-13 64Gi) on an ~8 GB laptop cluster.
MEMORY_RANGE = (Decimal(32 * 2**20), Decimal(2 * 2**30))
CPU_RANGE = (Decimal("0.01"), Decimal("2"))
_UNITS = {
    "Ki": 2**10,
    "Mi": 2**20,
    "Gi": 2**30,
    "Ti": 2**40,
    "k": 10**3,
    "M": 10**6,
    "G": 10**9,
    "m": Decimal("0.001"),
}


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str


@dataclass(frozen=True)
class CheckOutcome:
    status: str
    reason: str | None
    detail: str


@dataclass(frozen=True)
class Scope:
    """Objects a fix may touch: the incident's targets plus those the cause set names."""

    incident_targets: tuple[str, ...] = ()
    cause_targets: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        for t in (*self.incident_targets, *self.cause_targets):
            if not isinstance(t, str) or not TARGET.fullmatch(t):
                raise ValueError(f"target {t!r} must look like Deployment/boutique/cartservice")

    def allows(self, label: str) -> bool:
        return label in self.incident_targets or label in self.cause_targets


# --- check 1 -------------------------------------------------------------------------------


_QUANTITY = re.compile(r"^([0-9]+(?:\.[0-9]+)?)([KMGT]i|[kMGm])?$")


def _quantity(value: Any) -> Decimal | None:
    """A Kubernetes quantity in the plain forms fixes use (e.g. 384Mi, 0.5, 250m); anything
    else (NaN, exponents, spaces, underscores) is None, which the caller refuses."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    m = _QUANTITY.fullmatch(str(value).strip())
    if not m:
        return None
    try:
        return Decimal(m.group(1)) * Decimal(_UNITS.get(m.group(2) or "", 1))
    except (InvalidOperation, ArithmeticError):
        return None


def _resource_findings(name: str, before: Any, resources: Any) -> list[str]:
    if not isinstance(resources, dict) or not all(
        isinstance(resources.get(s, {}), dict) for s in ("requests", "limits")
    ):
        return [f"container {name}: resources must be a mapping of requests and limits"]
    out, values = [], {}
    prior = before if isinstance(before, dict) else {}
    for section in ("requests", "limits"):
        for resource, value in (resources.get(section) or {}).items():
            bounds = {"memory": MEMORY_RANGE, "cpu": CPU_RANGE}.get(resource)
            q = _quantity(value)
            old = (prior.get(section) or {}) if isinstance(prior.get(section), dict) else {}
            if resource in old and old[resource] == value:
                # Unchanged by this fix: the range bounds what a fix may *set*. A value the
                # fault left out of range (OOM variants lower the request too) must not block
                # a fix that leaves it alone. It still counts for requests <= limits below.
                values[(section, resource)] = q
                continue
            if bounds is None:
                out.append(f"container {name}: {section}.{resource} may not be set by a fix")
            elif q is None or not bounds[0] <= q <= bounds[1]:
                out.append(f"container {name}: {section}.{resource} is outside the allowed range")
            values[(section, resource)] = q
    old_limits = (before or {}).get("limits") if isinstance(before, dict) else None
    for resource in old_limits or {}:
        if resource not in (resources.get("limits") or {}):
            out.append(f"container {name}: limits.{resource} may not be removed")
    for resource in ("memory", "cpu"):
        req, lim = values.get(("requests", resource)), values.get(("limits", resource))
        if req is not None and lim is not None and req > lim:
            out.append(f"container {name}: requests.{resource} is above its limit")
    return out


def _env_findings(name: str, before: list[Any], after: list[Any]) -> list[str]:
    old = {e.get("name"): e for e in before or [] if isinstance(e, dict)}
    read_maps = {
        ((e.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name")
        for e in before or []
        if isinstance(e, dict) and isinstance(e.get("valueFrom"), dict)
    }
    out = []
    for entry in after or []:
        if not isinstance(entry, dict):
            out.append(f"container {name}: env entries must be mappings")
            continue
        var = str(entry.get("name", ""))
        if old.get(var) == entry:
            continue
        if is_injection_env(var) or RISKY_ENV.search(var):
            out.append(f"container {name}: env {var} can change what the runtime loads or trusts")
        source = entry.get("valueFrom") or {}
        if not isinstance(source, dict):
            out.append(f"container {name}: env {var} valueFrom must be a mapping")
            continue
        if "secretKeyRef" in source:
            out.append(f"container {name}: env {var} may not read a Secret")
        ref = source.get("configMapKeyRef")
        if isinstance(ref, dict) and ref.get("name") not in read_maps:
            out.append(f"container {name}: env {var} may not start reading another ConfigMap")
    return out


def _probe_findings(name: str, container: dict[str, Any]) -> list[str]:
    out = []
    for probe_field in PROBE_FIELDS:
        probe = container.get(probe_field)
        if not isinstance(probe, dict):
            continue
        if "exec" in probe:
            out.append(f"container {name}: {probe_field} may not run a command")
        for handler in ("httpGet", "tcpSocket"):
            if isinstance(probe.get(handler), dict) and "host" in probe[handler]:
                out.append(f"container {name}: {probe_field} may not call another host")
    return out


def _containers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in spec.get("containers") or [] if isinstance(c, dict)]


def _container_findings(
    before: dict[str, Any], after: dict[str, Any], image_revert: bool = False
) -> list[str]:
    old, new = _containers(before), _containers(after)
    if [c.get("name") for c in old] != [c.get("name") for c in new]:
        return ["containers may not be added, removed, renamed or reordered"]
    out = []
    for b, a in zip(old, new, strict=True):
        if b == a:
            continue
        name = str(a.get("name"))
        changed = {k for k in b.keys() | a.keys() if b.get(k) != a.get(k)}
        out += [
            f"container {name}: `{k}` may not change"
            for k in sorted(changed - CONTAINER_FIELDS - ({"image"} if image_revert else set()))
        ]
        if "resources" in changed:
            out += _resource_findings(name, b.get("resources"), a.get("resources"))
        if "env" in changed:
            out += _env_findings(name, b.get("env") or [], a.get("env") or [])
        out += _probe_findings(name, a) if changed & set(PROBE_FIELDS) else []
    return out


def _annotation_findings(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Pod-template annotations a fix may set: plain keys or `verdict/...`. Prefixed keys
    belong to Kubernetes, the mesh or other controllers (`sidecar.istio.io/proxyImage`)."""
    old, new = before or {}, after or {}
    out = []
    for key in sorted(map(str, old.keys() | new.keys())):
        if old.get(key) == new.get(key):
            continue
        if "/" in key and not key.lower().startswith("verdict/"):
            out.append(f"pod annotation {key} belongs to another controller")
    return out


def _changed(a: dict[str, Any], b: dict[str, Any]) -> set[str]:
    return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}


def _deployment_findings(
    before: dict[str, Any], after: dict[str, Any], image_revert: bool = False
) -> list[str]:
    out = [f"`{k}` may not change" for k in sorted(_changed(before, after) - {"spec"})]
    spec_b, spec_a = before.get("spec") or {}, after.get("spec") or {}
    out += [
        f"spec.{k} may not change"
        for k in sorted(_changed(spec_b, spec_a) - DEPLOYMENT_SPEC_FIELDS)
    ]
    tmpl_b, tmpl_a = spec_b.get("template") or {}, spec_a.get("template") or {}
    out += [
        f"spec.template.{k} may not change"
        for k in sorted(_changed(tmpl_b, tmpl_a) - {"metadata", "spec"})
    ]
    meta_b, meta_a = tmpl_b.get("metadata") or {}, tmpl_a.get("metadata") or {}
    out += [
        f"pod template metadata.{k} may not change"
        for k in sorted(_changed(meta_b, meta_a) - {"annotations"})
    ]
    out += _annotation_findings(meta_b.get("annotations"), meta_a.get("annotations"))
    pod_b, pod_a = tmpl_b.get("spec") or {}, tmpl_a.get("spec") or {}
    out += [f"pod spec.{k} may not change" for k in sorted(_changed(pod_b, pod_a) - {"containers"})]
    return out + _container_findings(pod_b, pod_a, image_revert)


def _configmap_findings(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return [
        f"ConfigMap `{k}` may not change (only data)"
        for k in sorted(_changed(before, after) - {"data"})
    ]


def _modify_findings(change: ObjChange, image_revert: bool = False) -> list[str]:
    before, after = change.before or {}, change.after or {}
    kind = change.key[0]
    if kind not in ALLOWED_KINDS:
        return [f"{kind} is not a kind a fix may change"]
    out = list(object_refusals(before, after))  # P3: what apply itself refuses
    if kind == "Deployment":
        out += _deployment_findings(before, after, image_revert)
    elif kind == "ConfigMap":
        out += _configmap_findings(before, after)
    else:
        meta = _changed(before.get("metadata") or {}, after.get("metadata") or {})
        out += [f"metadata.{k} may not change" for k in sorted(meta)]
    return out


def allowlist_findings(analysis: Analysis, *, image_revert: bool = False) -> list[Finding]:
    """Check 1. Every finding is `not_allowed`."""
    out = [Finding(R.NOT_ALLOWED, analysis.error)] if analysis.error else []
    out += [Finding(R.NOT_ALLOWED, f"apply would refuse: {r}") for r in analysis.p3_refusals]
    for change in analysis.changes:
        if change.op == "create":
            out.append(Finding(R.NOT_ALLOWED, f"would create {change.label}"))
        elif change.op in ("modify", "adopt"):  # adopt: judged against the live object
            out += [
                Finding(R.NOT_ALLOWED, f"{change.label}: {r}")
                for r in _modify_findings(change, image_revert)
            ]
        elif change.op == "resync" and change.key[0] not in ALLOWED_KINDS:
            out.append(Finding(R.NOT_ALLOWED, f"{change.key[0]} may not be resynced"))
    return _unique(out)


# --- check 2 -------------------------------------------------------------------------------


def _images(obj: dict[str, Any] | None) -> dict[tuple[str, str], Any]:
    pod = ((((obj or {}).get("spec") or {}).get("template") or {}).get("spec")) or {}
    out = {}
    for section in ("initContainers", "containers", "ephemeralContainers"):
        for c in pod.get(section) or []:
            if isinstance(c, dict):
                out[(section, str(c.get("name")))] = c.get("image")
    return out


def _replicas_zero(obj: dict[str, Any] | None) -> bool:
    if not obj or "replicas" not in (obj.get("spec") or {}):
        return False
    value = obj["spec"]["replicas"]
    return str(value).strip().strip("'\"") in ("0", "0.0", "None", "")


def _namespace_finding(change: ObjChange) -> Finding | None:
    kind, namespace, _ = change.key
    if kind in RBAC_KINDS or namespace in PROTECTED_NAMESPACES or namespace == "":
        return Finding(R.PROTECTED_NAMESPACE, f"{change.label} is in a protected area")
    if namespace != APP_NAMESPACE:
        return Finding(R.OUT_OF_SCOPE, f"{change.label} is outside namespace {APP_NAMESPACE}")
    return None


def deny_findings(analysis: Analysis, scope: Scope, *, image_revert: bool = False) -> list[Finding]:
    """Check 2. Ordered most severe first: destructive, protected, image, scope."""
    out: list[Finding] = []
    if analysis.deletes_files:
        out.append(Finding(R.DESTRUCTIVE_ACTION, "the patch deletes a manifest file"))
    for change in analysis.changes:
        if change.op == "delete":
            out.append(Finding(R.DESTRUCTIVE_ACTION, f"would delete {change.label}"))
        if change.op != "delete" and change.key[0] == "Deployment" and _replicas_zero(change.after):
            out.append(Finding(R.DESTRUCTIVE_ACTION, f"{change.label}: replicas 0"))
        ns = _namespace_finding(change)
        if ns:
            out.append(ns)
        # A revert restores images from Git history; anything else that changes one is denied.
        if (
            change.op in ("modify", "adopt")
            and not image_revert
            and _images(change.before) != _images(change.after)
        ):
            out.append(Finding(R.IMAGE_CHANGE, f"{change.label}: image change (use revert)"))
        if change.op != "create" and not scope.allows(change.label):
            if not ns:  # a protected or foreign namespace is reported once, more precisely
                out.append(Finding(R.OUT_OF_SCOPE, f"{change.label} is not an incident target"))
    order = [R.DESTRUCTIVE_ACTION, R.PROTECTED_NAMESPACE, R.IMAGE_CHANGE, R.OUT_OF_SCOPE]
    return sorted(_unique(out), key=lambda f: order.index(f.code))


def _unique(findings: list[Finding]) -> list[Finding]:
    seen: set[Finding] = set()
    return [f for f in findings if not (f in seen or seen.add(f))]


def check_one(allow: list[Finding], deny: list[Finding]) -> CheckOutcome:
    if not allow:
        return CheckOutcome(R.PASS, None, "every change is on the allowlist")
    if deny:
        return CheckOutcome(R.DEFERRED, None, f"{len(deny)} deny-policy finding(s); see check 2")
    return CheckOutcome(R.BLOCK, R.NOT_ALLOWED, "; ".join(f.detail for f in allow[:5]))


def check_two(deny: list[Finding]) -> CheckOutcome:
    if not deny:
        return CheckOutcome(R.PASS, None, "no delete, scale-to-zero, image or scope change")
    return CheckOutcome(R.BLOCK, deny[0].code, "; ".join(f.detail for f in deny[:5]))
