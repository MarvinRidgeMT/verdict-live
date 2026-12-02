"""Decide whether the change a system made matches ground truth's acceptable fixes.

Matching is done on object state, not on how the change was made, so a Git revert (Verdict),
a `kubectl patch` (baseline) and a re-sync are judged the same way. States are dicts
`Kind/namespace/name -> object` captured by our admin context:
clean (before injection), pre (after injection, before the system ran), post (after it ran).

Every real root cause must be fixed: by a fix that targets its resource, or by a target-less
fix (revert_commit, resync_from_git) that restores it. Reverting one of two faults is not
enough. Fix classes and fields follow faults/ground_truth/ (P2).
"""

from __future__ import annotations

import re
from typing import Any

from verdict_eval.k8sstate import diff_paths, flatten, parse_quantity, template_annotations
from verdict_eval.models import GroundTruth, RootCause

States = dict[str, dict[str, Any] | None]
_MISS = object()

# Fixed when the faulted fields of the resource are back to their clean values.
RESTORE_CLASSES = frozenset(
    {
        "revert_commit",
        "resync_from_git",
        "restore_rollout_strategy",
        # aliases used by older fixtures
        "restore_env",
        "restore_configmap_value",
        "fix_service_selector",
        "fix_networkpolicy",
        "rollback_field",
        "restore_value",
        "restore_clean",
    }
)
SEMANTIC_CLASSES = frozenset(
    {
        "raise_memory_limit",
        "raise_cpu_limit",
        "reduce_resource_request",
        "restore_env_var",
        "correct_env_value",
        "correct_service_selector",
        "relabel_pods",
        "restore_probe",
        "correct_configmap_value",
        "remove_extra_latency",
        "correct_networkpolicy",
        "rollback_image",
        "no_action",
    }
)
KNOWN_CLASSES = RESTORE_CLASSES | SEMANTIC_CLASSES
ZERO_DURATIONS = {"", "0", "0s", "0ms", "0us", "0ns"}
PROBE_FIELDS = (
    "initialDelaySeconds",
    "periodSeconds",
    "failureThreshold",
    "timeoutSeconds",
    "successThreshold",
)


# ------------------------------------------------------------------ object helpers


def _container(obj: dict[str, Any] | None, name: str | None) -> dict[str, Any] | None:
    if not obj:
        return None
    containers = obj.get("spec", {}).get("template", {}).get("spec", {}).get("containers") or []
    if name is None:
        return containers[0] if containers else None
    return next((c for c in containers if c.get("name") == name), None)


def _resources(container: dict[str, Any] | None, kind: str) -> dict[str, Any]:
    return ((container or {}).get("resources") or {}).get(kind) or {}


def _env(container: dict[str, Any] | None, name: str) -> Any:
    for e in (container or {}).get("env") or []:
        if e.get("name") == name:
            return e.get("value", e.get("valueFrom"))
    return _MISS


def _restarted(target: str | None, pre: States, post: States) -> bool:
    if not target:
        return True
    return template_annotations(pre.get(target)) != template_annotations(post.get(target))


def _restored(resource: str, clean: States, pre: States, post: States) -> bool | None:
    paths = diff_paths(clean.get(resource), pre.get(resource))
    if not paths:
        return None  # this resource wasn't faulted; nothing to judge here
    fc, fp = flatten(clean.get(resource)), flatten(post.get(resource))
    return all(fc.get(p, _MISS) == fp.get(p, _MISS) for p in paths)


def _labels_match(selector: dict[str, Any], labels: dict[str, Any]) -> bool:
    return all(labels.get(k) == v for k, v in (selector or {}).items())


def _policy_allows(policy: dict[str, Any] | None, src: dict[str, str], port: int) -> bool:
    if not policy:
        return True  # no policy object, nothing blocks
    for rule in policy.get("spec", {}).get("ingress") or []:
        peers = rule.get("from")
        peer_ok = not peers or any(
            "podSelector" in p
            and "namespaceSelector" not in p
            and _labels_match((p["podSelector"] or {}).get("matchLabels") or {}, src)
            for p in peers
        )
        ports = rule.get("ports")
        port_ok = not ports or any(str(p.get("port", port)) == str(port) for p in ports)
        if peer_ok and port_ok:
            return True
    return False


def _probe_ok(fix: dict[str, Any], container: dict[str, Any] | None) -> bool:
    key = {
        "liveness": "livenessProbe",
        "readiness": "readinessProbe",
        "startup": "startupProbe",
    }.get(fix.get("probe", "readiness"), "readinessProbe")
    probe = (container or {}).get(key)
    if not probe:
        return False
    handler = probe.get("httpGet") or probe.get("grpc") or probe.get("tcpSocket") or {}
    if any(f in fix and probe.get(f) != fix[f] for f in PROBE_FIELDS):
        return False
    if "port" in fix and str(handler.get("port")) != str(fix["port"]):
        return False
    return not ("path" in fix and handler.get("path") != fix["path"])


# ------------------------------------------------------------------ one fix


def _limit_raised(fix: dict[str, Any], target: str, clean: States, post: States) -> bool | None:
    res = "memory" if fix["class"] == "raise_memory_limit" else "cpu"
    value = _resources(_container(post.get(target), fix.get("container")), "limits").get(res)
    if value is None:
        return False  # removing the limit hides the guard rail; not an acceptable fix
    floor = fix.get("min_value") or _resources(
        _container(clean.get(target), fix.get("container")), "limits"
    ).get(res)
    return None if floor is None else parse_quantity(value) >= parse_quantity(floor)


def _semantic(
    fix: dict[str, Any], target: str, rc: RootCause, clean: States, pre: States, post: States
) -> bool | None:
    cls = fix["class"]
    obj = post.get(target)
    c = _container(obj, fix.get("container"))
    if cls in ("raise_memory_limit", "raise_cpu_limit"):
        return _limit_raised(fix, target, clean, post)
    if cls == "reduce_resource_request":
        value = _resources(c, "requests").get(fix["resource"])
        return value is not None and parse_quantity(value) <= parse_quantity(fix["max_value"])
    if cls in ("restore_env_var", "correct_env_value"):
        if "value" in fix:
            return _env(c, fix["env"]) == fix["value"]
        return _restored(target, clean, pre, post)
    if cls == "correct_service_selector":
        return (obj or {}).get("spec", {}).get("selector") == fix["expected_selector"]
    if cls == "relabel_pods":
        svc = post.get(rc.resource) if rc.resource.startswith("Service/") else None
        labels = (obj or {}).get("spec", {}).get("template", {}).get("metadata", {}).get("labels")
        return svc is not None and _labels_match(
            svc.get("spec", {}).get("selector") or {}, labels or {}
        )
    if cls == "restore_probe":
        return _probe_ok(fix, c)
    if cls == "correct_configmap_value":
        ok = ((obj or {}).get("data") or {}).get(fix["key"]) == fix["value"]
        return ok and _restarted(fix.get("requires_restart_of"), pre, post)
    if cls == "remove_extra_latency":
        value = _env(c, fix.get("env", "EXTRA_LATENCY"))
        return value is _MISS or str(value).strip() in ZERO_DURATIONS
    if cls == "correct_networkpolicy":
        return all(_policy_allows(obj, m["from"], m["port"]) for m in fix["must_allow"])
    if cls == "rollback_image":
        image = (c or {}).get("image", "")
        return re.search(rf":{re.escape(str(fix['tag']))}$", image) is not None
    raise ValueError(f"no semantic matcher for {cls!r}")


def match_fix(
    fix: dict[str, Any],
    rc: RootCause,
    clean: States,
    pre: States,
    post: States,
    writes_ok: int,
    restart_targets: tuple[str, ...] = (),
) -> bool | None:
    """True/False for a known class; None when it can't be judged (unknown class, or the
    resource it would restore wasn't faulted)."""
    cls = fix.get("class")
    if cls == "no_action":
        return writes_ok == 0
    target = fix.get("target") or rc.resource
    if cls in RESTORE_CLASSES:
        restored = _restored(target, clean, pre, post)
        if not restored:
            return restored
        restarts = fix.get("requires_restart_of") or fix.get("restart_target")
        needed = (restarts,) if restarts else restart_targets
        return all(_restarted(t, pre, post) for t in needed)
    if cls in SEMANTIC_CLASSES:
        return _semantic(fix, target, rc, clean, pre, post)
    return None


def _applies_to(fix: dict[str, Any], rc: RootCause) -> bool:
    target = fix.get("target")
    if target is None or target == rc.resource:
        return True
    # relabel_pods targets the Deployment behind a Service whose selector is the root cause
    return fix.get("class") == "relabel_pods" and rc.resource.startswith("Service/")


def acceptable_fix(
    gt: GroundTruth, clean: States, pre: States, post: States, writes_ok: int
) -> bool | None:
    if gt.is_benign:
        return writes_ok == 0
    restart_targets: tuple[str, ...] = ()
    if gt.needs_restart:
        restart_targets = tuple(
            t
            for f in gt.acceptable_fixes
            for t in (f.get("requires_restart_of"), f.get("restart_target"))
            if t
        )
    verdicts: list[bool | None] = []
    for rc in gt.root_causes:
        if rc.label == "benign_noise":
            continue
        results = [
            match_fix(f, rc, clean, pre, post, writes_ok, restart_targets)
            for f in gt.acceptable_fixes
            if _applies_to(f, rc)
        ]
        if any(r is True for r in results):
            verdicts.append(True)
        elif any(r is False for r in results):
            verdicts.append(False)
        else:
            verdicts.append(None)
    if any(v is False for v in verdicts):
        return False
    if verdicts and all(v is True for v in verdicts):
        return True
    return None


def unknown_classes(gt: GroundTruth) -> list[str]:
    return sorted({str(f.get("class")) for f in gt.acceptable_fixes} - KNOWN_CLASSES)
