"""Decide whether a fix can be tested on a copy, by comparing objects before and after.

Testable: the fix changes exactly one Deployment in `boutique`, optionally plus a ConfigMap
only that Deployment reads, and only in fields a copy can safely run before a human has
approved them (resources, env, probes without exec, image tag in the same repository,
ConfigMap data). Everything else is refused with a plain-words reason that the approval
page shows next to "not testable on a copy".
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from verify.shadow.guards import (
    GuardViolation,
    changed_data_keys,
    changed_env_names,
    check_configmap_shape,
    check_deployment_shape,
    refuse_injection_env,
    refuse_probe_hosts,
)
from verify.shadow.manifests import DEFAULT_NAMESPACE, ObjKey

NOT_TESTABLE = "not testable on a copy"

TESTABLE_CONTRACTS = frozenset(
    {
        "oom",
        "crashloop_env",
        "bad_probe",
        "stuck_rollout",
        "latency",
        "configmap_typo",
    }
)
UNTESTABLE_CONTRACTS: dict[str, str] = {
    "netpol_cascade": "the netpol_cascade family is fixed through a NetworkPolicy",
    "wrong_selector": "the wrong_selector family is fixed through a Service selector",
    "two_faults": "the two_faults family spans more than one Deployment",
    "benign_noise": "the benign_noise family has nothing to fix",
    "baseline_health": "baseline_health is not a fault family",
}

ALLOWED_CONTAINER_FIELDS = frozenset(
    {
        "resources",
        "env",
        "readinessProbe",
        "livenessProbe",
        "startupProbe",
        "image",
    }
)
ROLLOUT_FIELDS = (
    "spec.replicas",
    "spec.strategy",
    "spec.minReadySeconds",
    "spec.progressDeadlineSeconds",
    "spec.revisionHistoryLimit",
    "spec.paused",
)
VERDICT_ANNOTATION_PREFIX = "verdict/"


@dataclass(frozen=True)
class ScopeDecision:
    testable: bool
    reason: str | None
    target: ObjKey | None
    configmaps: tuple[ObjKey, ...] = ()


class _Refuse(Exception):
    pass


def changed_paths(a: Any, b: Any, prefix: str = "") -> list[str]:
    """Sorted leaf paths (`spec.x`, `l[1]`) where `a` and `b` differ."""
    if isinstance(a, dict) and isinstance(b, dict):
        paths: list[str] = []
        for key in sorted(set(a) | set(b), key=str):
            sub = f"{prefix}.{key}" if prefix else str(key)
            if key not in a or key not in b:
                paths.append(sub)
            else:
                paths.extend(changed_paths(a[key], b[key], sub))
        return sorted(paths)
    if isinstance(a, list) and isinstance(b, list):
        paths = []
        for i in range(max(len(a), len(b))):
            sub = f"{prefix}[{i}]"
            if i >= len(a) or i >= len(b):
                paths.append(sub)
            else:
                paths.extend(changed_paths(a[i], b[i], sub))
        return sorted(paths)
    return [] if a == b else [prefix]


def _pod_spec(dep: dict[str, Any]) -> dict[str, Any]:
    return ((dep.get("spec") or {}).get("template") or {}).get("spec") or {}


def _containers(dep: dict[str, Any]) -> list[dict[str, Any]]:
    spec = _pod_spec(dep)
    return list(spec.get("containers") or []) + list(spec.get("initContainers") or [])


def configmap_refs(dep: dict[str, Any]) -> set[str]:
    """Names of every ConfigMap a Deployment's pods read (env, envFrom, volumes)."""
    names: set[str] = set()
    for container in _containers(dep):
        for env in container.get("env") or []:
            ref = ((env.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name")
            if ref:
                names.add(ref)
        for source in container.get("envFrom") or []:
            ref = (source.get("configMapRef") or {}).get("name")
            if ref:
                names.add(ref)
    for volume in _pod_spec(dep).get("volumes") or []:
        ref = (volume.get("configMap") or {}).get("name")
        if ref:
            names.add(ref)
        for source in (volume.get("projected") or {}).get("sources") or []:
            ref = (source.get("configMap") or {}).get("name")
            if ref:
                names.add(ref)
    return names


def _reads_secret(dep: dict[str, Any]) -> bool:
    for container in _containers(dep):
        if any((e.get("valueFrom") or {}).get("secretKeyRef") for e in container.get("env") or []):
            return True
        if any(s.get("secretRef") for s in container.get("envFrom") or []):
            return True
    return any(v.get("secret") for v in _pod_spec(dep).get("volumes") or [])


def image_repository(image: str) -> str:
    """`registry/path/name:tag@sha256:...` -> `registry/path/name`."""
    name = image.split("@", 1)[0]
    slash = name.rfind("/")
    colon = name.rfind(":")
    return name[:colon] if colon > slash else name


def _without_containers(dep: dict[str, Any]) -> dict[str, Any]:
    stripped = copy.deepcopy(dep)
    pod = _pod_spec(stripped)
    pod.pop("containers", None)
    template_meta = (stripped.get("spec") or {}).get("template", {}).get("metadata") or {}
    annotations = template_meta.get("annotations") or {}
    for key in [k for k in annotations if str(k).startswith(VERDICT_ANNOTATION_PREFIX)]:
        del annotations[key]
    return stripped


def _check_container(name: str, before: dict[str, Any], after: dict[str, Any]) -> bool:
    paths = changed_paths(before, after)
    for path in paths:
        top = path.split(".", 1)[0].split("[", 1)[0]
        if top not in ALLOWED_CONTAINER_FIELDS:
            raise _Refuse(
                f"the fix changes containers[{name}].{path}; a copy only runs "
                "resource, env, probe and image-tag changes before approval"
            )
    if before.get("image") != after.get("image") and image_repository(
        str(before.get("image", ""))
    ) != image_repository(str(after.get("image", ""))):
        raise _Refuse(
            f"the fix changes the image repository of container {name}; "
            "only a tag or digest change can run on a copy"
        )
    refuse_injection_env(changed_env_names(before, after), f"container {name}")
    refuse_probe_hosts(name, after)
    return bool(paths)


def _check_deployment(key: ObjKey, before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Refuse changes a copy can't run; return True if a container changed."""
    outer = changed_paths(_without_containers(before), _without_containers(after))
    rollout = [p for p in outer if p.startswith(ROLLOUT_FIELDS)]
    other = [p for p in outer if p not in rollout]
    if other:
        raise _Refuse(
            f"the fix changes {other[0]} on {key}; a copy only runs resource, env, "
            "probe and image-tag changes before approval"
        )
    # initContainers are outside the allowlist: any change shows up in `outer` above.
    containers_before = {c["name"]: c for c in _pod_spec(before)["containers"]}
    containers_after = {c["name"]: c for c in _pod_spec(after)["containers"]}
    if containers_before.keys() != containers_after.keys():
        raise _Refuse(f"the fix adds or removes a container on {key}")
    container_changed = any(
        [
            _check_container(str(n), containers_before[n], containers_after[n])
            for n in containers_before
        ]
    )
    if rollout and not container_changed:
        raise _Refuse(
            f"the fix only changes rollout settings ({', '.join(rollout)}), which a "
            "fresh single-replica copy can't exercise"
        )
    if _reads_secret(after):
        raise _Refuse(f"{key} reads a Secret, and copies never get Secrets")
    return container_changed


def _check_kinds(changed: list[ObjKey], before: dict[ObjKey, Any], after: dict[ObjKey, Any]):
    for key in changed:
        if key.namespace == "":
            raise _Refuse(f"the fix changes cluster-scoped {key}")
        if key.namespace != DEFAULT_NAMESPACE:
            raise _Refuse(f"the fix changes {key} outside namespace {DEFAULT_NAMESPACE}")
        if key.kind == "Service":
            sel_b = (before[key].get("spec") or {}).get("selector")
            sel_a = (after[key].get("spec") or {}).get("selector")
            what = "the selector of " if sel_b != sel_a else ""
            raise _Refuse(f"the fix changes {what}{key}")
        if key.kind == "NetworkPolicy":
            raise _Refuse(f"the fix changes NetworkPolicy {key.namespace}/{key.name}")
        if key.kind not in ("Deployment", "ConfigMap"):
            raise _Refuse(f"the fix changes {key}, a kind copies don't cover")
        if key.kind == "ConfigMap":
            outside = [
                p
                for p in changed_paths(before[key], after[key])
                if p.split(".")[0] not in ("data",)
            ]
            if outside:
                raise _Refuse(f"the fix changes ConfigMap {key.name} outside data ({outside[0]})")
            refuse_injection_env(
                changed_data_keys(before[key], after[key]), f"ConfigMap {key.name}"
            )


def _consumers(cm: ObjKey, objects: dict[ObjKey, Any]) -> list[ObjKey]:
    return sorted(
        k
        for k, obj in objects.items()
        if k.kind == "Deployment" and k.namespace == cm.namespace and cm.name in configmap_refs(obj)
    )


def _pick_target(changed: list[ObjKey], after: dict[ObjKey, Any]) -> ObjKey:
    deployments = [k for k in changed if k.kind == "Deployment"]
    if len(deployments) > 1:
        names = ", ".join(k.name for k in deployments)
        raise _Refuse(f"the fix changes more than one Deployment ({names})")
    for cm in (k for k in changed if k.kind == "ConfigMap"):
        users = _consumers(cm, after)
        if deployments and deployments[0] not in users:
            raise _Refuse(
                f"ConfigMap {cm.namespace}/{cm.name} is not used by "
                f"{deployments[0]}, the Deployment the fix changes"
            )
        if not users:
            raise _Refuse(f"no Deployment uses ConfigMap {cm.namespace}/{cm.name}")
        if len(users) > 1:
            names = ", ".join(k.name for k in users)
            raise _Refuse(f"ConfigMap {cm.name} is read by more than one Deployment ({names})")
        if not deployments:
            deployments = users
    return deployments[0]


def _check_shapes(
    changed: list[ObjKey], before: dict[ObjKey, Any], after: dict[ObjKey, Any]
) -> None:
    for key in changed:
        for side, objects in (("before", before), ("after", after)):
            if key.kind == "Deployment":
                check_deployment_shape(objects[key], f"{key} ({side} the fix)")
            elif key.kind == "ConfigMap":
                check_configmap_shape(objects[key], f"{key} ({side} the fix)")


def _decide(before: dict[ObjKey, Any], after: dict[ObjKey, Any], contract: str) -> ScopeDecision:
    if contract in UNTESTABLE_CONTRACTS:
        raise _Refuse(f"contract {contract}: {UNTESTABLE_CONTRACTS[contract]}")
    if contract not in TESTABLE_CONTRACTS:
        raise _Refuse(f"unknown contract {contract!r}")
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    if added:
        raise _Refuse(f"the fix adds {added[0]}; copies only test edits")
    if removed:
        raise _Refuse(f"the fix removes {removed[0]}; copies only test edits")
    changed = sorted(k for k in before if before[k] != after[k])
    if not changed:
        raise _Refuse("the fix changes no Kubernetes object")
    _check_shapes(changed, before, after)
    _check_kinds(changed, before, after)
    target = _pick_target(changed, after)
    container_changed = _check_deployment(target, before[target], after[target])
    if not container_changed and not any(k.kind == "ConfigMap" for k in changed):
        raise _Refuse(
            f"the fix only bumps annotations on {target}, so the copy would test Git HEAD unchanged"
        )
    refs = sorted(ObjKey("ConfigMap", target.namespace, n) for n in configmap_refs(after[target]))
    missing = [k for k in refs if k not in after]
    if missing:
        raise _Refuse(f"{target} reads {missing[0]}, which is not in platform/manifests")
    return ScopeDecision(testable=True, reason=None, target=target, configmaps=tuple(refs))


def decide(before: dict[ObjKey, Any], after: dict[ObjKey, Any], contract: str) -> ScopeDecision:
    """Compare manifests before and after the fix; never raises for an out-of-scope fix."""
    try:
        return _decide(before, after, contract)
    except (_Refuse, GuardViolation) as refusal:
        return ScopeDecision(testable=False, reason=f"{NOT_TESTABLE}: {refusal}", target=None)
