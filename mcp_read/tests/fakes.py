"""Fake HTTP backends and a fixture cluster/repo for offline tests.

The Kubernetes, Prometheus and Jaeger payloads follow the real API response shapes (core/v1,
apps/v1, Prometheus HTTP API v1, Jaeger api/v3 OTLP JSON and legacy JSON). Timestamps are relative
to the time the fixture is built so time-window filters behave like they would live.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp_read.gitread import GitReader
from mcp_read.jaeger import JaegerClient
from mcp_read.kube import KubeReader
from mcp_read.prom import PromClient
from mcp_read.timeutil import iso
from mcp_read.tools import Backends

NS = "boutique"
DEPLOYED_PLACEHOLDER = "DEPLOYED_SHA"


@dataclass
class FakeResponse:
    status_code: int = 200
    body: Any = None
    text_body: str | None = None

    def json(self) -> Any:
        if self.body is None:
            raise ValueError("no JSON body")
        return self.body

    @property
    def text(self) -> str:
        return self.text_body if self.text_body is not None else json.dumps(self.body)

    # streaming interface used by mcp_read.httpread.bounded_get
    headers: dict[str, str] = field(default_factory=dict)
    closed: bool = False

    def iter_content(self, chunk_size: int):
        data = self.text.encode()
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]

    def close(self) -> None:
        self.closed = True


Route = FakeResponse | Callable[[dict[str, Any]], FakeResponse]


@dataclass
class FakeHttp:
    """GET-only fake session. Routes are keyed by URL path; unknown paths answer 404."""

    routes: dict[str, Route] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def get(
        self, url: str, params: Any = None, timeout: float | None = None, stream: bool = False
    ) -> FakeResponse:
        path = urlparse(url).path
        params = dict(params or {})
        self.calls.append((path, params))
        route = self.routes.get(path)
        if route is None:
            return FakeResponse(
                404, {"kind": "Status", "message": f"{path} not found", "code": 404}
            )
        return route(params) if callable(route) else route


def ok(body: Any) -> FakeResponse:
    return FakeResponse(200, body)


# -- Kubernetes fixture --------------------------------------------------------------------------


def _meta(name: str, kind_owner: tuple[str, str] | None = None, **extra: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "name": name,
        "namespace": NS,
        "uid": f"uid-{name}",
        "resourceVersion": "4242",
        "creationTimestamp": iso(datetime.now(UTC) - timedelta(hours=5)),
        "labels": {"app": name.split("-")[0] if "-" in name else name},
    }
    if kind_owner:
        meta["ownerReferences"] = [
            {
                "apiVersion": "apps/v1",
                "kind": kind_owner[0],
                "name": kind_owner[1],
                "controller": True,
                "uid": "x",
            }
        ]
    meta.update(extra)
    return meta


def _container(name: str, image: str, mem_limit: str) -> dict[str, Any]:
    return {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "terminationMessagePath": "/dev/termination-log",
        "terminationMessagePolicy": "FallbackToLogsOnError",
        "ports": [{"containerPort": 7070, "protocol": "TCP"}],
        "env": [
            {
                "name": "REDIS_ADDR",
                "valueFrom": {
                    "configMapKeyRef": {"name": "cartservice-config", "key": "REDIS_ADDR"}
                },
            }
        ]
        if "cart" in image
        else [],
        "resources": {
            "requests": {"cpu": "200m", "memory": "64Mi"},
            "limits": {"cpu": "300m", "memory": mem_limit},
        },
    }


def deployment(
    name: str,
    mem_limit: str,
    image_tag: str = "v0.10.3",
    managers: tuple[str, ...] = ("verdict-sync",),
) -> dict[str, Any]:
    image = f"us-central1-docker.pkg.dev/google-samples/microservices-demo/{name}:{image_tag}"
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _meta(
            name,
            annotations={
                "verdict/commit": DEPLOYED_PLACEHOLDER,
                "deployment.kubernetes.io/revision": "3",
                "kubectl.kubernetes.io/last-applied-configuration": '{"huge": true}',
            },
            managedFields=[{"manager": m, "operation": "Update"} for m in managers],
            generation=3,
        ),
        "spec": {
            "replicas": 1,
            "revisionHistoryLimit": 10,
            "progressDeadlineSeconds": 600,
            "selector": {"matchLabels": {"app": name}},
            "strategy": {"type": "RollingUpdate"},
            "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {
                    "containers": [_container("server", image, mem_limit)],
                    "dnsPolicy": "ClusterFirst",
                    "restartPolicy": "Always",
                },
            },
        },
        "status": {"replicas": 1, "availableReplicas": 1, "readyReplicas": 1},
    }


def replicaset(deploy: str, suffix: str) -> dict[str, Any]:
    return {"kind": "ReplicaSet", "metadata": _meta(f"{deploy}-{suffix}", ("Deployment", deploy))}


def pod(
    name: str,
    rs: str,
    *,
    phase: str = "Running",
    ready: bool = True,
    restarts: int = 0,
    state: dict | None = None,
    last_state: dict | None = None,
    mem_limit: str = "128Mi",
    conditions: list | None = None,
    image: str | None = None,
) -> dict[str, Any]:
    app = rs.rsplit("-", 1)[0]
    image = image or f"us-central1-docker.pkg.dev/google-samples/microservices-demo/{app}:v0.10.3"
    status_cond = conditions or [
        {"type": "PodScheduled", "status": "True"},
        {
            "type": "Ready",
            "status": "True" if ready else "False",
            "reason": None if ready else "ContainersNotReady",
            "message": None if ready else "containers with unready status: [server]",
        },
    ]
    return {
        "kind": "Pod",
        "metadata": {**_meta(name, ("ReplicaSet", rs)), "labels": {"app": app}},
        "spec": {
            "nodeName": "verdict-control-plane" if phase != "Pending" else None,
            "containers": [_container("server", image, mem_limit)],
        },
        "status": {
            "phase": phase,
            "conditions": status_cond,
            "containerStatuses": []
            if phase == "Pending"
            else [
                {
                    "name": "server",
                    "image": image,
                    "ready": ready,
                    "restartCount": restarts,
                    "state": state
                    or {"running": {"startedAt": iso(datetime.now(UTC) - timedelta(hours=4))}},
                    "lastState": last_state or {},
                }
            ],
        },
    }


def event(
    reason: str,
    obj: tuple[str, str],
    message: str,
    ago: timedelta,
    *,
    etype: str = "Warning",
    count: int = 1,
    name: str | None = None,
) -> dict[str, Any]:
    ts = iso(datetime.now(UTC) - ago)
    return {
        "metadata": {
            "name": name or f"{obj[1]}.{reason}.{int(ago.total_seconds())}",
            "namespace": NS,
            "creationTimestamp": ts,
        },
        "involvedObject": {"kind": obj[0], "name": obj[1], "namespace": NS},
        "reason": reason,
        "message": message,
        "type": etype,
        "count": count,
        "firstTimestamp": ts,
        "lastTimestamp": ts,
    }


CART_POD = "cartservice-5c9d8f7b6-xk2lp"
FRONTEND_POD = "frontend-6b7f9c8d4-abcde"
CHECKOUT_POD = "checkoutservice-7a1e2b3c4-q9w8e"
REDIS_POD = "redis-cart-5f6e7d8c9-r3d1s"
TERMINATION_LOG_TEXT = "java.lang.OutOfMemoryError: heap  <- termination message (log text)"


def cluster_objects(deployed_sha: str = "0" * 40) -> dict[str, Any]:
    now = datetime.now(UTC)
    oom_last = {
        "terminated": {
            "reason": "OOMKilled",
            "exitCode": 137,
            "message": TERMINATION_LOG_TEXT,
            "startedAt": iso(now - timedelta(minutes=4)),
            "finishedAt": iso(now - timedelta(minutes=2)),
        }
    }
    deployments = [
        deployment("frontend", "128Mi"),
        deployment("cartservice", "64Mi", managers=("verdict-sync", "fault-injector")),
        deployment("checkoutservice", "128Mi"),
        deployment("redis-cart", "256Mi"),
    ]
    for d in deployments:
        d["metadata"]["annotations"]["verdict/commit"] = deployed_sha
    pods = [
        pod(FRONTEND_POD, "frontend-6b7f9c8d4"),
        pod(
            CART_POD,
            "cartservice-5c9d8f7b6",
            ready=False,
            restarts=3,
            mem_limit="64Mi",
            state={
                "waiting": {
                    "reason": "CrashLoopBackOff",
                    "message": "back-off 40s restarting failed container=server",
                }
            },
            last_state=oom_last,
        ),
        pod(
            CHECKOUT_POD,
            "checkoutservice-7a1e2b3c4",
            phase="Pending",
            ready=False,
            conditions=[
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "reason": "Unschedulable",
                    "message": "0/1 nodes are available: 1 Insufficient memory.",
                }
            ],
        ),
        pod(
            REDIS_POD,
            "redis-cart-5f6e7d8c9",
            restarts=1,
            last_state={
                "terminated": {
                    "reason": "Error",
                    "exitCode": 1,
                    "finishedAt": iso(now - timedelta(hours=3)),
                }
            },
        ),
    ]
    replicasets = [
        replicaset("frontend", "6b7f9c8d4"),
        replicaset("cartservice", "5c9d8f7b6"),
        replicaset("checkoutservice", "7a1e2b3c4"),
        replicaset("redis-cart", "5f6e7d8c9"),
    ]
    events = [
        event(
            "BackOff",
            ("Pod", CART_POD),
            "Back-off restarting failed container server",
            timedelta(minutes=3),
            count=2,
            name="e1",
        ),
        event(
            "BackOff",
            ("Pod", CART_POD),
            "Back-off restarting failed container server",
            timedelta(minutes=1),
            count=3,
            name="e2",
        ),
        event(
            "FailedScheduling",
            ("Pod", CHECKOUT_POD),
            "0/1 nodes are available: 1 Insufficient memory.",
            timedelta(minutes=2),
        ),
        event(
            "Pulled",
            ("Pod", FRONTEND_POD),
            "Container image already present",
            timedelta(hours=2),
            etype="Normal",
        ),
    ]
    return {"deployments": deployments, "pods": pods, "replicasets": replicasets, "events": events}


def kube_routes(objs: dict[str, Any]) -> dict[str, Route]:
    base = f"/api/v1/namespaces/{NS}"
    apps = f"/apis/apps/v1/namespaces/{NS}"
    routes: dict[str, Route] = {
        f"{base}/pods": ok({"items": objs["pods"]}),
        f"{base}/events": ok({"items": objs["events"]}),
        f"{apps}/replicasets": ok({"items": objs["replicasets"]}),
        f"{apps}/deployments": ok({"items": objs["deployments"]}),
        f"{base}/configmaps/cartservice-config": ok(
            {
                "kind": "ConfigMap",
                "metadata": _meta("cartservice-config"),
                "data": {"REDIS_ADDR": "redis-cart:6379"},
            }
        ),
        f"{base}/services/cartservice": ok(
            {
                "kind": "Service",
                "metadata": _meta("cartservice"),
                "spec": {
                    "selector": {"app": "cartservice"},
                    "ports": [{"port": 7070, "targetPort": 7070}],
                },
            }
        ),
        f"{base}/secrets/redis-password": ok({"kind": "Secret", "data": {"p": "c2VjcmV0"}}),
        "/api/v1/nodes/verdict-control-plane": ok(
            {
                "kind": "Node",
                "metadata": {"name": "verdict-control-plane"},
                "status": {"allocatable": {"memory": "7Gi"}},
            }
        ),
    }
    for p in objs["pods"]:
        routes[f"{base}/pods/{p['metadata']['name']}"] = ok(p)
    for d in objs["deployments"]:
        routes[f"{apps}/deployments/{d['metadata']['name']}"] = ok(d)

    def cart_logs(params: dict[str, Any]) -> FakeResponse:
        if params.get("previous") == "true":
            lines = [f"2026-11-30T10:00:0{i}Z INFO cart request {i}" for i in range(8)]
            lines += ["2026-11-30T10:00:09Z ERROR GC overhead limit exceeded"]
        else:
            lines = [f"2026-11-30T10:01:{i:02d}Z INFO started cart server {i}" for i in range(30)]
            lines += ["2026-11-30T10:01:31Z WARN redis slow", "2026-11-30T10:01:32Z ERROR boom"]
        tail = int(params.get("tailLines", len(lines)))
        return FakeResponse(200, text_body="\n".join(lines[-tail:]) + "\n")

    routes[f"{base}/pods/{CART_POD}/log"] = cart_logs
    return routes


# -- Prometheus / Jaeger fixtures ----------------------------------------------------------------


def prom_routes() -> dict[str, Route]:
    def query_range(params: dict[str, Any]) -> FakeResponse:
        start, end, step = float(params["start"]), float(params["end"]), int(params["step"])
        n = int((end - start) // step) + 1
        series = [
            {
                "metric": {"__name__": "traces_span_metrics_calls_total", "service_name": svc},
                "values": [[start + i * step, str(base + i * 0.5)] for i in range(n)],
            }
            for svc, base in (("frontend", 10.0), ("cartservice", 2.0))
        ]
        return ok({"status": "success", "data": {"resultType": "matrix", "result": series}})

    def query(params: dict[str, Any]) -> FakeResponse:
        return ok(
            {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"__name__": "up", "job": "kube-state-metrics"},
                            "value": [1, "1"],
                        }
                    ],
                },
            }
        )

    return {"/api/v1/query_range": query_range, "/api/v1/query": query}


def _otlp_span(
    trace_id: str,
    span_id: str,
    parent: str | None,
    name: str,
    start_ns: int,
    dur_ms: float,
    error: bool = False,
    message: str = "",
) -> dict[str, Any]:
    span = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(start_ns + int(dur_ms * 1_000_000)),
        "attributes": [{"key": "rpc.system", "value": {"stringValue": "grpc"}}],
        "status": {"code": 2, "message": message} if error else {},
    }
    if parent:
        span["parentSpanId"] = parent
    return span


def otlp_traces(count: int, errors: int, now: datetime) -> dict[str, Any]:
    """``count`` frontend->cartservice traces; the first ``errors`` have an erroring cart span."""
    front, cart = [], []
    for i in range(count):
        tid = f"{i + 1:032x}"
        start = int((now - timedelta(minutes=5, seconds=i)).timestamp() * 1e9)
        dur = 20.0 + i * 7
        front.append(_otlp_span(tid, f"{i:015x}a", None, "GET /cart", start, dur))
        cart.append(
            _otlp_span(
                tid,
                f"{i:015x}b",
                f"{i:015x}a",
                "hipstershop.CartService/GetCart",
                start + 1_000_000,
                dur - 2,
                error=i < errors,
                message="connection refused" if i < errors else "",
            )
        )

    def rs(service: str, spans: list) -> dict[str, Any]:
        return {
            "resource": {
                "attributes": [{"key": "service.name", "value": {"stringValue": service}}]
            },
            "scopeSpans": [{"spans": spans}],
        }

    return {"resourceSpans": [rs("frontend", front), rs("cartservice", cart)]}


def jaeger_v3_routes(now: datetime, count: int = 30, errors: int = 25) -> dict[str, Route]:
    data = otlp_traces(count, errors, now)

    def search(params: dict[str, Any]) -> FakeResponse:
        depth = int(params.get("query.search_depth", 20))
        if params.get("query.service_name") not in ("frontend", "cartservice"):
            return FakeResponse(404, {"error": {"httpCode": 404, "message": "No traces found"}})
        trimmed = {
            "resourceSpans": [
                {**r, "scopeSpans": [{"spans": r["scopeSpans"][0]["spans"][:depth]}]}
                for r in data["resourceSpans"]
            ]
        }
        return ok({"result": trimmed})

    routes: dict[str, Route] = {
        "/api/v3/services": ok({"services": ["cartservice", "checkoutservice", "frontend"]}),
        "/api/v3/traces": search,
        "/api/dependencies": ok(
            {
                "data": [
                    {"parent": "frontend", "child": "cartservice", "callCount": 120},
                    {"parent": "checkoutservice", "child": "cartservice", "callCount": 30},
                ]
            }
        ),
    }
    one = {
        "resourceSpans": [
            {**r, "scopeSpans": [{"spans": r["scopeSpans"][0]["spans"][:1]}]}
            for r in data["resourceSpans"]
        ]
    }
    routes[f"/api/v3/traces/{1:032x}"] = ok({"result": one})
    return routes


# -- Git fixture ---------------------------------------------------------------------------------

CART_MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cartservice
  labels:
    app: cartservice
spec:
  replicas: 1
  selector:
    matchLabels:
      app: cartservice
  template:
    metadata:
      labels:
        app: cartservice
    spec:
      containers:
      - name: server
        image: us-central1-docker.pkg.dev/google-samples/microservices-demo/cartservice:v0.10.3
        ports:
        - containerPort: 7070
        env:
        - name: REDIS_ADDR
          valueFrom:
            configMapKeyRef:
              name: cartservice-config
              key: REDIS_ADDR
        resources:
          requests:
            cpu: 200m
            memory: 64Mi
          limits:
            cpu: 300m
            memory: {mem}
---
apiVersion: v1
kind: Service
metadata:
  name: cartservice
spec:
  selector:
    app: cartservice
  ports:
  - port: 7070
    targetPort: 7070
"""


def _git(repo: Path, *args: str, when: datetime | None = None, author: str = "Dana Kim") -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": "dk@example.com",
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": "dk@example.com",
    }
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when.isoformat()
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@dataclass
class GitFixture:
    path: Path
    shas: dict[str, str]


def make_git_repo(repo: Path) -> GitFixture:
    now = datetime.now(UTC)
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, ".gitignore", "runs/\n.secrets/\nplatform/audit/*.log\n")
    _write(repo, "platform/manifests/kustomization.yaml", "resources:\n- boutique/cart.yaml\n")
    _write(repo, "platform/manifests/boutique/cart.yaml", CART_MANIFEST.format(mem="128Mi"))
    _write(repo, "platform/manifests/boutique/frontend.yaml", "# frontend\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial manifests", when=now - timedelta(hours=3))
    shas = {"initial": _git(repo, "rev-parse", "HEAD")}

    _write(repo, "faults/suite/train/oom-cart-a.yaml", "id: oom-cart-a\nfamily: oom\n")
    _git(repo, "add", "-A")
    _git(
        repo, "commit", "-q", "-m", "add oom-cart-a variant spec", when=now - timedelta(minutes=50)
    )
    shas["faults_only"] = _git(repo, "rev-parse", "HEAD")

    _write(repo, "platform/manifests/boutique/frontend.yaml", "# frontend v2\n")
    _write(repo, "faults/ground_truth/oom-cart-a.yaml", "root_causes: [memory_limit_too_low]\n")
    _git(repo, "add", "-A")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "wip: oom-cart-a ground truth + frontend",
        when=now - timedelta(minutes=40),
    )
    shas["mixed"] = _git(repo, "rev-parse", "HEAD")

    _write(repo, "platform/manifests/boutique/frontend.yaml", "# frontend v3 replicas tweak\n")
    _git(repo, "add", "-A")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "bump frontend replicas for the weekend",
        when=now - timedelta(minutes=20),
        author="Priya Natarajan",
    )
    shas["decoy"] = _git(repo, "rev-parse", "HEAD")
    return GitFixture(repo, shas)


def make_backends(
    git: GitFixture, *, legacy_jaeger: bool = False, deployed: str = "decoy"
) -> Backends:
    """``deployed`` names the fixture commit the live Deployments are stamped with."""
    now = datetime.now(UTC)
    objs = cluster_objects(deployed_sha=git.shas[deployed])
    jaeger_routes = jaeger_v3_routes(now)
    if legacy_jaeger:
        from mcp_read.jaeger import otlp_to_traces

        traces = otlp_to_traces(otlp_traces(30, 25, now))
        jaeger_routes = {
            "/api/services": ok({"data": ["cartservice", "frontend"]}),
            "/api/traces": ok({"data": traces}),
            "/api/dependencies": jaeger_routes["/api/dependencies"],
        }
    return Backends(
        kube=KubeReader("https://k8s.test", FakeHttp(kube_routes(objs))),
        prom=PromClient("http://prom.test", FakeHttp(prom_routes())),
        jaeger=JaegerClient("http://jaeger.test", FakeHttp(jaeger_routes)),
        git=GitReader(git.path),
        default_namespace=NS,
    )
