"""In-memory stand-ins for the cluster, Prometheus, Alertmanager and the frontend, plus
builders for kubectl-shaped JSON. Used by verify's tests; other packages (eval, audit)
may use them to test code that calls verify without a cluster.

The object shapes follow `kubectl get -o json` for apps/v1 Deployments, v1 Pods,
v1 Services and discovery.k8s.io/v1 EndpointSlices.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from verify import checks as checks_mod
from verify.config import APP_NAMESPACE
from verify.drift import DriftReport
from verify.gitops import ObjKey
from verify.kube import KubeError
from verify.targets import resolve

NS = APP_NAMESPACE
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

BOUTIQUE = (
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "redis-cart",
    "shippingservice",
)

_RESOURCE_ALIASES = {
    "deployment": "deployments",
    "pod": "pods",
    "service": "services",
    "configmap": "configmaps",
    "networkpolicy": "networkpolicies",
    "endpointslices.discovery.k8s.io": "endpointslices",
}


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


# --- builders ----------------------------------------------------------------------------


def deployment(
    name: str,
    *,
    replicas: int = 1,
    available: int | None = None,
    updated: int | None = None,
    status_replicas: int | None = None,
    generation: int = 1,
    observed_generation: int | None = None,
    progressing: tuple[str, str] = ("True", "NewReplicaSetAvailable"),
    memory_limit: str = "128Mi",
    env: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": NS, "generation": generation},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "image": f"example/{name}:v1",
                            "env": env or [],
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "64Mi"},
                                "limits": {"cpu": "200m", "memory": memory_limit},
                            },
                        }
                    ]
                },
            },
        },
        "status": {
            "observedGeneration": (
                generation if observed_generation is None else observed_generation
            ),
            "replicas": replicas if status_replicas is None else status_replicas,
            "updatedReplicas": replicas if updated is None else updated,
            "availableReplicas": replicas if available is None else available,
            "conditions": [
                {"type": "Available", "status": "True"},
                {"type": "Progressing", "status": progressing[0], "reason": progressing[1]},
            ],
        },
    }


def pod(
    app: str,
    suffix: str = "7d9f8-abcde",
    *,
    ready: bool = True,
    restarts: int = 0,
    last_terminated: tuple[str, datetime] | None = None,
    waiting: str | None = None,
    terminating: bool = False,
) -> dict[str, Any]:
    status: dict[str, Any] = {"restartCount": restarts, "name": "server", "ready": ready}
    status["state"] = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    if last_terminated:
        reason, finished = last_terminated
        status["lastState"] = {"terminated": {"reason": reason, "finishedAt": iso(finished)}}
    meta: dict[str, Any] = {"name": f"{app}-{suffix}", "namespace": NS, "labels": {"app": app}}
    if terminating:
        meta["deletionTimestamp"] = iso(T0)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": meta,
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [status],
        },
    }


def service(name: str, selector: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": NS},
        "spec": {
            "selector": {"app": name} if selector is None else selector,
            "ports": [{"port": 80, "targetPort": 8080}],
        },
    }


def endpointslice(svc: str, ready: int = 1, not_ready: int = 0) -> dict[str, Any]:
    endpoints = [
        {"addresses": [f"10.0.0.{i}"], "conditions": {"ready": True}} for i in range(ready)
    ]
    endpoints += [
        {"addresses": [f"10.0.1.{i}"], "conditions": {"ready": False}} for i in range(not_ready)
    ]
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {
            "name": f"{svc}-x1",
            "namespace": NS,
            "labels": {"kubernetes.io/service-name": svc},
        },
        "endpoints": endpoints,
    }


# --- fakes -------------------------------------------------------------------------------


@dataclass(frozen=True)
class FakeKube:
    """Answers `get <resource> -n boutique -o json` and `get <kind> <name> -n ns -o json`."""

    resources: dict[str, tuple[dict[str, Any], ...]]

    def get_json(self, args: list[str]) -> dict[str, Any]:
        positional, skip = [], False
        for a in args:
            if skip:
                skip = False
            elif a in ("-n", "-o", "-l", "--namespace", "--selector"):
                skip = True
            elif not a.startswith("-"):
                positional.append(a)
        if positional[:1] != ["get"]:
            raise KubeError(args, 1, "unsupported")
        resource = _RESOURCE_ALIASES.get(positional[1], positional[1])
        namespace = args[args.index("-n") + 1] if "-n" in args else None
        items = [
            copy.deepcopy(i)
            for i in self.resources.get(resource, ())
            if namespace is None or i["metadata"].get("namespace") == namespace
        ]
        if len(positional) >= 3:
            for item in items:
                if item["metadata"]["name"] == positional[2]:
                    return item
            raise KubeError(args, 1, f'Error from server (NotFound): "{positional[2]}" not found')
        return {"items": items}

    def with_items(self, resource: str, items: list[dict[str, Any]]) -> FakeKube:
        return FakeKube({**self.resources, resource: tuple(items)})

    def replace_named(self, resource: str, name: str, new: dict[str, Any]) -> FakeKube:
        items = [new if i["metadata"]["name"] == name else i for i in self.resources[resource]]
        return self.with_items(resource, items)

    def drop_named(self, resource: str, name: str) -> FakeKube:
        items = [i for i in self.resources[resource] if i["metadata"]["name"] != name]
        return self.with_items(resource, items)


def healthy_kube(names: tuple[str, ...] = BOUTIQUE) -> FakeKube:
    return FakeKube(
        {
            "deployments": tuple(deployment(n) for n in names),
            "pods": tuple(pod(n) for n in names),
            "services": tuple(service(n) for n in names),
            "endpointslices": tuple(endpointslice(n) for n in names),
            "configmaps": (),
            "networkpolicies": (),
        }
    )


@dataclass(frozen=True)
class FakeProm:
    error_ratio: dict[str, float] = field(default_factory=dict)
    rps: dict[str, float] = field(default_factory=dict)
    p95_ms: dict[str, float] = field(default_factory=dict)
    memory_ratio: dict[str, float] = field(default_factory=dict)
    fail: bool = False

    def vector(self, query: str, label: str = "service_name") -> dict[str, float]:
        if self.fail:
            from verify.http import HttpError

            raise HttpError("prometheus unreachable")
        table = {
            checks_mod.error_ratio_query(): self.error_ratio,
            checks_mod.request_rate_query(): self.rps,
            checks_mod.latency_p95_query(): self.p95_ms,
            checks_mod.memory_headroom_query(): self.memory_ratio,
        }
        if query not in table:
            raise AssertionError(f"unexpected query {query}")
        return dict(table[query])


TRACED = tuple(s for s in BOUTIQUE if s != "redis-cart")


def healthy_prom() -> FakeProm:
    return FakeProm(
        error_ratio={s: 0.0 for s in TRACED},
        rps={s: 2.0 for s in TRACED},
        p95_ms={s: 40.0 for s in TRACED},
        memory_ratio={f"{s}-7d9f8-abcde": 0.5 for s in BOUTIQUE},
    )


@dataclass(frozen=True)
class FakeAlerts:
    alerts: tuple[dict[str, Any], ...] = ()

    def active_alerts(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(a) for a in self.alerts]


def alert(name: str, fingerprint: str, **labels: str) -> dict[str, Any]:
    return {
        "fingerprint": fingerprint,
        "labels": {"alertname": name, "namespace": NS, **labels},
        "status": {"state": "active"},
        "startsAt": iso(T0),
    }


@dataclass(frozen=True)
class FakeFrontend:
    steps: tuple[tuple[str, bool, str], ...] = (
        ("home", True, "HTTP 200"),
        ("product", True, "HTTP 200"),
        ("add_to_cart", True, "HTTP 200"),
    )

    def probe(self) -> list[tuple[str, bool, str]]:
        return list(self.steps)


def broken_frontend(step: str = "add_to_cart", detail: str = "HTTP 500") -> FakeFrontend:
    base = FakeFrontend().steps
    return FakeFrontend(tuple((s, s != step, detail if s == step else d) for s, _, d in base))


@dataclass(frozen=True)
class FakeDrift:
    drifted: frozenset[ObjKey] = frozenset()

    def __call__(self, keys: list[ObjKey]) -> list[DriftReport]:
        return [
            DriftReport(k, True, k in self.drifted, ("-  memory: 256Mi", "+  memory: 64Mi"))
            if k in self.drifted
            else DriftReport(k, True, False, ())
            for k in keys
        ]


def later(ts: datetime, seconds: float) -> datetime:
    return ts + timedelta(seconds=seconds)


INCIDENT = "inc-0123456789ab"


def context(
    *,
    kube: FakeKube | None = None,
    prom: FakeProm | None = None,
    alerts: FakeAlerts | None = None,
    frontend: FakeFrontend | None = None,
    drift: FakeDrift | None = None,
    targets: tuple[str, ...] = (),
    repo: Path = Path("."),
    audit_dir: Path = Path("/nonexistent-audit"),
    now: datetime | None = None,
    prev_poll_at: datetime | None = None,
    snapshot: dict[str, Any] | None = None,
    incident: dict[str, Any] | None = None,
) -> checks_mod.CheckContext:
    kube = kube or healthy_kube()
    return checks_mod.CheckContext(
        kube=kube,
        prom=prom or healthy_prom(),
        alerts=alerts or FakeAlerts(),
        frontend=frontend or FakeFrontend(),
        drift=drift or FakeDrift(),
        targets=resolve(targets, kube),
        incident_id=INCIDENT,
        repo=repo,
        audit_dir=audit_dir,
        started_at=T0,
        now=now or later(T0, 60),
        prev_poll_at=prev_poll_at,
        snapshot=snapshot,
        incident=incident,
    )


__all__ = [
    "BOUTIQUE",
    "INCIDENT",
    "context",
    "FakeAlerts",
    "FakeDrift",
    "FakeFrontend",
    "FakeKube",
    "FakeProm",
    "T0",
    "alert",
    "broken_frontend",
    "deployment",
    "endpointslice",
    "healthy_kube",
    "healthy_prom",
    "iso",
    "later",
    "pod",
    "service",
]


# --- a mutable cluster for apply/undo tests ----------------------------------------------

_KIND_RESOURCE = {
    "Deployment": "deployments",
    "ConfigMap": "configmaps",
    "Service": "services",
    "NetworkPolicy": "networkpolicies",
    "Secret": "secrets",
}


class LiveCluster:
    """Objects keyed by (kind, namespace, name). Reads like FakeKube; writes like the
    real applier (strategic merge patch / server-side apply), recording who wrote what.
    `forbid` lists identities whose writes fail with a 403, as RBAC would."""

    def __init__(self, objects: dict[ObjKey, dict[str, Any]], forbid: frozenset[str] = frozenset()):
        self.objects = {k: copy.deepcopy(v) for k, v in objects.items()}
        self.forbid = forbid
        self.calls: list[tuple[str, str | None, ObjKey, dict[str, Any]]] = []

    def get_json(self, args: list[str]) -> dict[str, Any]:
        resources: dict[str, list[dict[str, Any]]] = {}
        for (kind, _ns, _name), obj in self.objects.items():
            resources.setdefault(_KIND_RESOURCE.get(kind, kind.lower() + "s"), []).append(obj)
        resources.setdefault("pods", [])
        resources.setdefault("endpointslices", [])
        frozen = {k: tuple(v) for k, v in resources.items()}
        return FakeKube(frozen).get_json(args)

    def _check(self, identity: str | None, key: ObjKey) -> None:
        if identity in self.forbid:
            raise KubeError(
                ["patch", key[0].lower(), key[2]],
                1,
                f'Error from server (Forbidden): {key[0].lower()}s "{key[2]}" '
                f"is forbidden: User cannot patch",
            )

    def patch(self, key: ObjKey, patch: dict[str, Any], identity: str | None) -> None:
        from verify.smp import apply_delta

        self._check(identity, key)
        self.calls.append(("patch", identity, key, copy.deepcopy(patch)))
        self.objects[key] = apply_delta(self.objects[key], patch)

    def server_side_apply(self, obj: dict[str, Any], identity: str | None) -> None:
        from verify.smp import apply_delta

        meta = obj["metadata"]
        key = (obj["kind"], meta.get("namespace", ""), meta["name"])
        self._check(identity, key)
        if key not in self.objects:
            raise KubeError(["apply"], 1, "Error from server (Forbidden): cannot create")
        self.calls.append(("apply", identity, key, copy.deepcopy(obj)))
        self.objects[key] = apply_delta(self.objects[key], obj)
