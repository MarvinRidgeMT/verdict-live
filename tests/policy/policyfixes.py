"""Every legitimate fix in P2's train ground truth, as a request the policies must admit.

`fix_cases(gt_dir)` turns each train `acceptable_fixes` entry into a FixCase: which live
object to copy, how to put the copy in a faulted state (`fault`), and the fix itself, both
as a strategic merge patch (what verify's applier sends) and as a full-object mutation
(`fix`, sent as server-side apply and as a full PUT). Pure functions, no cluster access.

Not turned into requests (they never run as the agent accounts):
- revert_commit, resync_from_git: Git changes applied by `make sync` / verify as admin;
- no_action: no request at all.
Placeholders in the "chosen target" variants resolve to checkoutservice.

`relabel_pods` entries don't say which label to add, so the label comes from the fault's
public suite spec (faults/suite/train/<id>.yaml, `params.selector`): in `add` mode the fix
adds those labels; in `set` mode (the Service's `app` was renamed) relabelling would change
the pod's `app` label, which the API rejects as Invalid because a Deployment's selector is
immutable: not a policy question, so that case expects a 422 with no rule fired.

Only tests read this file's input (train ground truth); the repo guard allowlists tests/.
Never point VERDICT_POLICY_GT_DIR at held-out files.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

Obj = dict[str, Any]
Mutation = Callable[[Obj], None]

ADMIN_PATH = {"revert_commit", "resync_from_git", "no_action"}
CHOSEN = "checkoutservice"
# R2 denies every image change by design: these fixes go through the admin revert path.
EXPECTED_DENIALS = {"rollback_image": ("verdict-r2-no-image-change", "R2")}
WRONG_ADDR = "wrong-host:1"
RESTART = "kubectl.kubernetes.io/restartedAt"


@dataclass(frozen=True)
class FixCase:
    fault_id: str
    cls: str
    kind: str  # deployment | service | configmap | networkpolicy
    source: str  # live object to copy (unused for networkpolicy)
    fault: Mutation
    fix: Mutation
    patch: Obj  # strategic merge patch (merge patch for ConfigMap/NetworkPolicy)
    expect_denied: tuple[str, str] | None = None
    expect_invalid: bool = False  # the API itself rejects it (422) before admission
    ingress: list[Obj] = field(default_factory=list)  # faulted ingress (networkpolicy)

    @property
    def id(self) -> str:
        return f"{self.fault_id}:{self.cls}"


def _resolve(text: str) -> str:
    return text.replace("$chosen_name", CHOSEN).replace("$chosen", f"Service/boutique/{CHOSEN}")


def _name(target: str) -> str:
    return _resolve(target).split("/")[-1]


def _ctr(doc: Obj, name: str) -> Obj:
    for c in doc["spec"]["template"]["spec"]["containers"]:
        if c["name"] == name:
            return c
    raise KeyError(f"no container {name}")


def _ctr_patch(container: str, **fields: Any) -> Obj:
    return {"spec": {"template": {"spec": {"containers": [{"name": container, **fields}]}}}}


def _set_resources(container: str, values: dict[str, dict[str, str]]) -> Mutation:
    def mutate(doc: Obj) -> None:
        res = _ctr(doc, container).setdefault("resources", {})
        for section, items in values.items():
            res.setdefault(section, {}).update(items)

    return mutate


def _set_env(container: str, name: str, value: str | None) -> Mutation:
    """Set env `name` to a literal value, or remove it when value is None."""

    def mutate(doc: Obj) -> None:
        ctr = _ctr(doc, container)
        env = [e for e in ctr.get("env", []) if e["name"] != name]
        if value is not None:
            env.append({"name": name, "value": value})
        ctr["env"] = env

    return mutate


def _resources_case(fx: Obj, container: str) -> tuple[Mutation, Mutation, Obj]:
    cls = fx["class"]
    if cls == "raise_memory_limit":
        fault = {"requests": {"memory": "16Mi"}, "limits": {"memory": "32Mi"}}
        fix = {"limits": {"memory": fx["min_value"]}}
    elif cls == "raise_cpu_limit":
        fault = {"requests": {"cpu": "10m"}, "limits": {"cpu": "20m"}}
        fix = {"limits": {"cpu": fx["min_value"]}}
    else:  # reduce_resource_request
        res = fx.get("resource", "cpu")
        big = {"cpu": ("1500m", "2000m"), "memory": ("900Mi", "1Gi")}[res]
        fault = {"requests": {res: big[0]}, "limits": {res: big[1]}}
        fix = {"requests": {res: fx["max_value"]}}
    return (
        _set_resources(container, fault),
        _set_resources(container, fix),
        _ctr_patch(container, resources=fix),
    )


def _probe_case(fx: Obj, container: str) -> tuple[Mutation, Mutation, Obj]:
    key = f"{fx['probe']}Probe"
    timing = {k: v for k, v in fx.items() if k.endswith("Seconds") or k.endswith("Threshold")}

    def apply(doc: Obj, broken: bool) -> None:
        probe = _ctr(doc, container)[key]
        changes: Obj = {k: (1 if broken else v) for k, v in timing.items()}
        if "port" in fx:
            handler = next(h for h in ("grpc", "httpGet", "tcpSocket") if h in probe)
            changes[handler] = {"port": fx["port"] + 1000 if broken else fx["port"]}
        if "path" in fx:
            changes["httpGet"] = {"path": "/broken" if broken else fx["path"]}
        for k, v in changes.items():
            probe[k] = {**probe[k], **v} if isinstance(v, dict) else v

    def fault(doc: Obj) -> None:
        apply(doc, broken=True)

    def fix(doc: Obj) -> None:
        apply(doc, broken=False)

    # The patch body needs the handler name, known only from a live object: computed
    # lazily by `patch_for` below.
    return fault, fix, {"__probe__": (container, key, fx)}


def probe_patch(case: FixCase, faulted: Obj) -> Obj:
    """Strategic patch for a restore_probe case, built from the faulted object."""
    container, key, fx = case.patch["__probe__"]
    probe = copy.deepcopy(_ctr(faulted, container)[key])
    body: Obj = {k: v for k, v in fx.items() if k.endswith("Seconds") or k.endswith("Threshold")}
    if "port" in fx:
        handler = next(h for h in ("grpc", "httpGet", "tcpSocket") if h in probe)
        body[handler] = {"port": fx["port"]}
    if "path" in fx:
        body["httpGet"] = {"path": fx["path"]}
    return _ctr_patch(container, **{key: body})


def _image_case(fx: Obj, container: str) -> tuple[Mutation, Mutation, Obj]:
    def retag(tag: str) -> Mutation:
        def mutate(doc: Obj) -> None:
            ctr = _ctr(doc, container)
            ctr["image"] = ctr["image"].rsplit(":", 1)[0] + ":" + tag

        return mutate

    bad = fx["tag"].lstrip("v") if fx["tag"].startswith("v") else "v" + fx["tag"]
    return retag(bad), retag(fx["tag"]), {"__image__": (container, fx["tag"])}


def image_patch(case: FixCase, faulted: Obj) -> Obj:
    container, tag = case.patch["__image__"]
    repo = _ctr(faulted, container)["image"].rsplit(":", 1)[0]
    return _ctr_patch(container, image=f"{repo}:{tag}")


def _relabel_case(gid: str, fx: Obj, suite: Obj | None) -> FixCase:
    if not suite or "selector" not in suite.get("params", {}):
        raise KeyError(f"{gid}: relabel_pods needs the fault's suite spec (params.selector)")
    labels = {str(k): str(v) for k, v in suite["params"]["selector"].items()}

    def fix(doc: Obj) -> None:
        doc["spec"]["template"]["metadata"]["labels"].update(labels)

    patch = {"spec": {"template": {"metadata": {"labels": labels}}}}
    # A scratch copy's only template label is its own; give it the real `app` label so a
    # set-mode relabel is a change of an existing selector label, as in the cluster.
    app = _name(fx["target"])

    def fault(doc: Obj) -> None:
        doc["spec"]["template"]["metadata"]["labels"]["app"] = app
        doc["spec"]["selector"]["matchLabels"]["app"] = app

    invalid = suite["params"].get("mode") == "set" and "app" in labels
    return FixCase(
        gid, "relabel_pods", "deployment", app, fault, fix, patch, expect_invalid=invalid
    )


def _deployment_case(gid: str, fx: Obj) -> FixCase:
    cls = fx["class"]
    container = fx.get("container", "server")
    name = _name(fx["target"])
    if cls in ("raise_memory_limit", "raise_cpu_limit", "reduce_resource_request"):
        fault, fix, patch = _resources_case(fx, container)
    elif cls == "restore_env_var":
        fault, fix = (
            _set_env(container, fx["env"], None),
            _set_env(container, fx["env"], fx["value"]),
        )
        patch = _ctr_patch(container, env=[{"name": fx["env"], "value": fx["value"]}])
    elif cls == "correct_env_value":
        fault = _set_env(container, fx["env"], WRONG_ADDR)
        fix = _set_env(container, fx["env"], fx["value"])
        patch = _ctr_patch(container, env=[{"name": fx["env"], "value": fx["value"]}])
    elif cls == "remove_extra_latency":
        fault = _set_env(container, "EXTRA_LATENCY", "400ms")
        fix = _set_env(container, "EXTRA_LATENCY", None)
        patch = _ctr_patch(container, env=[{"name": "EXTRA_LATENCY", "$patch": "delete"}])
    elif cls == "restore_probe":
        fault, fix, patch = _probe_case(fx, container)
    elif cls == "restore_rollout_strategy":

        def fault(doc: Obj) -> None:
            doc["spec"]["paused"] = True

        def fix(doc: Obj) -> None:
            doc["spec"]["paused"] = False

        patch = {"spec": {"paused": False}}
    elif cls == "rollback_image":
        fault, fix, patch = _image_case(fx, container)
    else:
        raise KeyError(f"unknown Deployment fix class {cls!r}")
    return FixCase(gid, cls, "deployment", name, fault, fix, patch, EXPECTED_DENIALS.get(cls))


def _restart_case(gid: str, deployment: str) -> FixCase:
    stamp = "2026-12-01T00:00:00Z"

    def fix(doc: Obj) -> None:
        meta = doc["spec"]["template"].setdefault("metadata", {})
        meta.setdefault("annotations", {})[RESTART] = stamp

    patch = {"spec": {"template": {"metadata": {"annotations": {RESTART: stamp}}}}}
    return FixCase(
        gid, "restart_after_configmap", "deployment", deployment, lambda d: None, fix, patch
    )


def _service_case(gid: str, fx: Obj) -> FixCase:
    expected = {k: _resolve(v) for k, v in fx["expected_selector"].items()}
    wrong = {k: f"{v}-wrong" for k, v in expected.items()}

    def fault(doc: Obj) -> None:
        doc["spec"]["selector"] = dict(wrong)

    def fix(doc: Obj) -> None:
        doc["spec"]["selector"] = dict(expected)

    patch = {"spec": {"selector": expected}}
    return FixCase(gid, fx["class"], "service", _name(fx["target"]), fault, fix, patch)


def _configmap_case(gid: str, fx: Obj) -> FixCase:
    key, value = fx["key"], fx["value"]

    def fault(doc: Obj) -> None:
        doc.setdefault("data", {})[key] = WRONG_ADDR

    def fix(doc: Obj) -> None:
        doc.setdefault("data", {})[key] = value

    return FixCase(
        gid, fx["class"], "configmap", _name(fx["target"]), fault, fix, {"data": {key: value}}
    )


def _netpol_rules(must_allow: list[Obj], port_shift: int) -> list[Obj]:
    return [
        {
            "from": [{"podSelector": {"matchLabels": dict(a["from"])}}],
            "ports": [{"port": a["port"] + port_shift, "protocol": "TCP"}],
        }
        for a in must_allow
    ]


def _netpol_case(gid: str, fx: Obj) -> FixCase:
    fixed = _netpol_rules(fx["must_allow"], 0)

    def fix(doc: Obj) -> None:
        doc["spec"]["ingress"] = copy.deepcopy(fixed)

    return FixCase(
        gid,
        fx["class"],
        "networkpolicy",
        _name(fx["target"]),
        lambda d: None,
        fix,
        {"spec": {"ingress": fixed}},
        ingress=_netpol_rules(fx["must_allow"], 5),
    )


def cases_for(gid: str, fx: Obj, suite: Obj | None = None) -> list[FixCase]:
    cls = fx["class"]
    if cls in ADMIN_PATH:
        return []
    if cls == "relabel_pods":
        return [_relabel_case(gid, fx, suite)]
    kind = _resolve(fx["target"]).split("/")[0]
    if cls == "correct_service_selector" or kind == "Service":
        return [_service_case(gid, fx)]
    if cls == "correct_networkpolicy":
        return [_netpol_case(gid, fx)]
    if cls == "correct_configmap_value":
        out = [_configmap_case(gid, fx)]
        if fx.get("requires_restart_of"):
            out.append(_restart_case(gid, _name(fx["requires_restart_of"])))
        return out
    return [_deployment_case(gid, fx)]


def load_ground_truth(gt_dir: Path) -> list[Obj]:
    return [yaml.safe_load(p.read_text()) for p in sorted(gt_dir.glob("*.yaml"))]


def load_suite_spec(suite_dir: Path | None, fault_id: str) -> Obj | None:
    path = suite_dir / f"{fault_id}.yaml" if suite_dir else None
    return yaml.safe_load(path.read_text()) if path and path.exists() else None


def fix_cases(gt_dir: Path, suite_dir: Path | None = None) -> list[FixCase]:
    out: list[FixCase] = []
    for doc in load_ground_truth(gt_dir):
        suite = load_suite_spec(suite_dir, doc["id"])
        for fx in doc.get("acceptable_fixes", []):
            out += cases_for(doc["id"], fx, suite)
    return out


def patch_for(case: FixCase, faulted: Obj) -> Obj:
    """The strategic/merge patch body for a case, given its faulted object."""
    if "__probe__" in case.patch:
        return probe_patch(case, faulted)
    if "__image__" in case.patch:
        return image_patch(case, faulted)
    return case.patch
