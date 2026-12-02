"""NetworkPolicy cascade: an ingress allowlist that leaves out a legitimate caller or port.

A policy that selects a pod isolates it for ingress: only the listed callers on the listed ports
get through (traffic from the pod's own node, so kubelet probes, is still allowed). The guarded
pod stays Running and Ready with no restarts; the failures surface UPSTREAM, in the caller that
can no longer connect (frontend 500s, checkout errors, HighErrorRate on the caller).

Online Boutique ships an optional `network-policies` kustomize component with one policy per
service, named after the service (`cartservice`, `redis-cart`, ...). If the target policy already
exists we replace its spec (keeping any egress section); otherwise we create it.

kindnet (like most iptables/nftables CNIs) only evaluates NEW connections; established ones
survive a policy change. The callers' gRPC/redis connections are long-lived, so a new policy alone
might not bite for a long time. We therefore also roll the guarded Deployment, the way an operator
would to drop existing connections: the callers reconnect and the new connections are filtered.
"""

from __future__ import annotations

from typing import Any

from faults.families._common import Change, GetDoc
from faults.model import Component, Target
from faults.ops import pointer

# Sync never prunes and the agent cannot delete, so reverting or resyncing leaves a created
# policy in place: those are not fixes for this family (validate enforces it).
GIT_UNDO_WORKS = False

LABELS = ("networkpolicy_blocks_dependency",)

# Commit messages. {svc} is the guarded service (the policy's app selector).
MESSAGES = {
    "netpol_tighten": (
        "restrict ingress to {svc}",
        "lock down {svc} to known callers",
        "network policy for {svc}",
        "add ingress allowlist for {svc}",
        "limit which services can reach {svc}",
        "deny ingress to {svc} except expected clients",
    ),
}

API_VERSION = "networking.k8s.io/v1"
MAX_PORT = 65535
PARAM_KEYS = {"pod_selector", "allow_from", "ports"}


def cause_label(params: dict[str, Any]) -> str:
    return "networkpolicy_blocks_dependency"


def _is_label_map(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and bool(value)
        and all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in value.items())
    )


def check_params(params: dict[str, Any], targets: tuple[Target, ...]) -> list[str]:
    problems: list[str] = []
    if len(targets) != 1 or targets[0].kind != "NetworkPolicy":
        problems.append("targets must be exactly one NetworkPolicy")
    if not _is_label_map(params.get("pod_selector")):
        problems.append("params.pod_selector must be a non-empty map of label -> value")
    allow = params.get("allow_from")
    if not isinstance(allow, list) or not allow or not all(_is_label_map(a) for a in allow):
        problems.append("params.allow_from must be a non-empty list of label maps")
    ports = params.get("ports")
    if (
        not isinstance(ports, list)
        or not ports
        or not all(
            isinstance(p, int) and not isinstance(p, bool) and 1 <= p <= MAX_PORT for p in ports
        )
    ):
        problems.append(f"params.ports must be a non-empty list of ints in 1..{MAX_PORT}")
    extra = set(params) - PARAM_KEYS
    if extra:
        problems.append(f"unknown params {sorted(extra)}")
    return problems


def _ingress(params: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "from": [{"podSelector": {"matchLabels": dict(sel)}} for sel in params["allow_from"]],
            "ports": [{"protocol": "TCP", "port": int(p)} for p in params["ports"]],
        }
    ]


def desired_spec(params: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    """The policy spec the params describe. An existing spec keeps its egress section and any
    policy types it already had, so only ingress changes."""
    current = current or {}
    types = list(current.get("policyTypes") or [])
    if "Ingress" not in types:
        types = ["Ingress", *types]
    spec: dict[str, Any] = {
        "podSelector": {"matchLabels": dict(params["pod_selector"])},
        "policyTypes": types,
        "ingress": _ingress(params),
    }
    if "egress" in current:
        spec["egress"] = current["egress"]
    return spec


def build_policy(target: Target, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": API_VERSION,
        "kind": "NetworkPolicy",
        "metadata": {"name": target.name, "namespace": target.namespace},
        "spec": desired_spec(params),
    }


def _guarded_deployment(target: Target, params: dict[str, Any], getdoc: GetDoc) -> Target | None:
    app = params["pod_selector"].get("app")
    if not app:
        return None
    dep = Target("Deployment", target.namespace, app)
    return dep if getdoc(dep) is not None else None


def plan(component: Component, target: Target, getdoc: GetDoc) -> list[Change]:
    params = component.params
    svc = params["pod_selector"].get("app") or target.name
    restart = _guarded_deployment(target, params, getdoc)
    context = {"svc": svc}
    existing = getdoc(target)
    if existing is None:
        return [
            Change(
                target=target,
                new_object=build_policy(target, params),
                restart=restart,
                change_kind="netpol_tighten",
                context=context,
            )
        ]
    spec = desired_spec(params, existing.get("spec"))
    ops = (
        ()
        if existing.get("spec") == spec
        else (
            {
                "op": "replace" if "spec" in existing else "add",
                "path": pointer("spec"),
                "value": spec,
            },
        )
    )
    return [
        Change(
            target=target, ops=ops, restart=restart, change_kind="netpol_tighten", context=context
        )
    ]
