"""verdict-read: read-only MCP server for investigating incidents on the kind-verdict cluster.

Safe by construction: it uses only the read-only ``verdict-reader`` kubeconfig, refuses to start
if that account can change anything, issues GET requests only, caps every output, denies Git
paths that hold ground truth, and logs every call with an evidence id.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests
from mcp.server.fastmcp import FastMCP

from mcp_read import tools as t
from mcp_read.calllog import logged_call
from mcp_read.gitread import GitError, GitReader, PathDenied
from mcp_read.jaeger import JaegerClient
from mcp_read.kube import KubeError, reader_from_kubeconfig
from mcp_read.paths import REPO_ROOT
from mcp_read.prom import PromClient, PromQLRejected

SERVER_NAME = "verdict-read"
log = logging.getLogger("mcp_read")

EXPECTED_ERRORS: tuple[type[BaseException], ...] = (
    ValueError,
    PermissionError,
    LookupError,
    KubeError,
    PathDenied,
    PromQLRejected,
    GitError,
    RuntimeError,
    requests.RequestException,
    subprocess.TimeoutExpired,
)

# (verb, resource) pairs the reader must NOT be allowed to do anywhere.
FORBIDDEN_CHECKS: tuple[tuple[str, ...], ...] = (
    ("delete", "*.*"),
    ("delete", "pods"),
    ("delete", "deployments.apps"),
    ("delete", "configmaps"),
    ("delete", "services"),
    ("delete", "networkpolicies.networking.k8s.io"),
    ("delete", "namespaces"),
    ("deletecollection", "pods"),
    ("create", "pods"),
    ("create", "deployments.apps"),
    ("patch", "deployments.apps"),
    ("update", "deployments.apps"),
    ("patch", "configmaps"),
    ("patch", "services"),
    ("create", "pods", "--subresource=exec"),
    ("get", "secrets"),
    ("list", "secrets"),
)


class UnsafeConfiguration(RuntimeError):
    """verdict-read refuses to start."""


def default_kubeconfig() -> Path:
    return Path(
        os.environ.get("VERDICT_READER_KUBECONFIG", REPO_ROOT / ".secrets" / "reader.kubeconfig")
    )


Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)


def self_check(
    kubeconfig: Path, runner: Runner = _run, namespaces: tuple[str, ...] = ("boutique",)
) -> None:
    """Refuse to start unless the kubeconfig exists and its account can't write or read secrets.

    Each check is asked cluster-wide (ClusterRoleBindings) and again in every namespace the
    tools default to: `can-i --all-namespaces` does not see grants from a namespaced RoleBinding,
    which is exactly how the patcher accounts get their rights."""
    if not kubeconfig.is_file():
        raise UnsafeConfiguration(
            f"reader kubeconfig not found at {kubeconfig}; run `make kubeconfigs` first"
        )
    scopes = [("--all-namespaces",), *(("-n", ns) for ns in namespaces)]
    allowed = []
    for check in FORBIDDEN_CHECKS:
        verb, resource, *extra = check
        for scope in scopes:
            cmd = [
                "kubectl",
                "--kubeconfig",
                str(kubeconfig),
                "auth",
                "can-i",
                verb,
                resource,
                *scope,
                *extra,
            ]
            proc = runner(cmd)
            answer = proc.stdout.strip().lower()
            if proc.returncode not in (0, 1) or answer not in ("yes", "no"):
                raise UnsafeConfiguration(
                    f"can-i self-check failed for `{verb} {resource}`: "
                    f"{(proc.stderr or proc.stdout).strip()[:200]}"
                )
            if answer == "yes":
                where = (
                    "cluster-wide" if scope[0] == "--all-namespaces" else f"in namespace {scope[1]}"
                )
                allowed.append(f"{' '.join(check)} {where}")
    if allowed:
        raise UnsafeConfiguration(
            "refusing to start: the kubeconfig is not read-only; it can " + "; ".join(allowed)
        )


def backends_from_env() -> t.Backends:
    kubeconfig = default_kubeconfig()
    namespace = os.environ.get("VERDICT_NAMESPACE", "boutique")
    self_check(kubeconfig, namespaces=(namespace,))
    session = requests.Session()
    return t.Backends(
        kube=reader_from_kubeconfig(kubeconfig),
        prom=PromClient(os.environ.get("VERDICT_PROM_URL", "http://localhost:9090"), session),
        jaeger=JaegerClient(
            os.environ.get("VERDICT_JAEGER_URL", "http://localhost:16686"), session
        ),
        git=GitReader(Path(os.environ.get("VERDICT_REPO_ROOT", REPO_ROOT))),
        default_namespace=os.environ.get("VERDICT_NAMESPACE", "boutique"),
    )


def build_server(b: t.Backends, **fastmcp_kwargs: Any) -> FastMCP:
    mcp = FastMCP(
        SERVER_NAME,
        instructions=(
            "Read-only investigation tools for the Online Boutique app on the kind-verdict "
            "cluster (namespace 'boutique'). Every result starts with an evidence_id; cite it "
            "when you rely on that result. Outputs are capped at ~8,000 characters: narrow "
            "queries instead of asking for more. Nothing here can change the cluster or Git."
        ),
        **fastmcp_kwargs,
    )
    ns_default = b.default_namespace

    def call(tool: str, args: dict[str, Any], hint: str, fn: Callable[[], str]) -> str:
        return logged_call(tool, args, hint, fn, EXPECTED_ERRORS)

    @mcp.tool()
    def list_pods(namespace: str = ns_default) -> str:
        """List every pod in a namespace with its owner (Deployment), phase, status reason
        (e.g. CrashLoopBackOff, ImagePullBackOff), ready containers (x/y), total restarts, age
        and node. Start here to see which workloads are unhealthy."""
        return call(
            "list_pods",
            {"namespace": namespace},
            "pass a different namespace",
            lambda: t.list_pods(b, namespace),
        )

    @mcp.tool()
    def get_resource(kind: str, name: str, namespace: str = ns_default) -> str:
        """Get one object as YAML (spec and status), with managedFields, resourceVersion, uid
        and last-applied annotations removed. kind is one of Pod, Deployment, ReplicaSet,
        Service, Endpoints, EndpointSlice, ConfigMap, NetworkPolicy, Node (short names like
        deploy, svc, cm, netpol work). Secrets are always refused. Node ignores namespace."""
        return call(
            "get_resource",
            {"kind": kind, "name": name, "namespace": namespace},
            "fetch a smaller object (e.g. the Pod instead of the Node)",
            lambda: t.get_resource(b, kind, name, namespace),
        )

    @mcp.tool()
    def get_events(
        namespace: str = ns_default, since_minutes: int = 30, involved_object: str | None = None
    ) -> str:
        """Kubernetes events in a namespace from the last since_minutes (max 360), oldest
        first, deduplicated with counts merged. involved_object filters to one object: either
        'Kind/name' (e.g. 'Pod/cartservice-7d4b9c-x2k1p', 'Deployment/frontend') or a name
        substring (e.g. 'cartservice')."""
        args = {
            "namespace": namespace,
            "since_minutes": since_minutes,
            "involved_object": involved_object,
        }
        return call(
            "get_events",
            args,
            "lower since_minutes or set involved_object",
            lambda: t.get_events(b, namespace, since_minutes, involved_object),
        )

    @mcp.tool()
    def get_logs(
        pod: str,
        container: str | None = None,
        since_minutes: int = 15,
        tail: int = 200,
        previous: bool = False,
        grep: str | None = None,
        namespace: str = ns_default,
    ) -> str:
        """Log lines of one pod container, newest last. container defaults to the pod's first
        container. previous=True reads the instance that crashed before the last restart (use
        it for CrashLoopBackOff and OOMKilled). tail caps lines returned (max 2000). grep keeps
        only lines containing a case-insensitive literal substring; 'a|b' matches either (no
        regex). grep searches the last 5000 lines."""
        args = {
            "pod": pod,
            "container": container,
            "since_minutes": since_minutes,
            "tail": tail,
            "previous": previous,
            "grep": grep,
            "namespace": namespace,
        }
        return call(
            "get_logs",
            args,
            "lower tail or since_minutes, or add grep",
            lambda: t.get_logs(b, pod, container, since_minutes, tail, previous, grep, namespace),
        )

    @mcp.tool()
    def prom_query(promql: str, minutes: int = 30, step_s: int = 30) -> str:
        """Prometheus range query over the last `minutes` (max 360) at step_s resolution.
        Returns per series: labels, min, max, last value and a compact downsampled series.
        Rejected: ranges over 6h, regex matchers on __name__, selectors without a metric name.
        Times out after 10s. Aggregate (sum by (service) ...) to keep results small."""
        return call(
            "prom_query",
            {"promql": promql, "minutes": minutes, "step_s": step_s},
            "aggregate with sum/avg by (...) or topk, or add label matchers",
            lambda: t.prom_query(b, promql, minutes, step_s),
        )

    @mcp.tool()
    def prom_instant(promql: str) -> str:
        """Prometheus instant query (value now) for a PromQL expression. Same guard as
        prom_query: no regex on __name__, no selectors without a metric name, no ranges over
        6h, 10s timeout."""
        return call(
            "prom_instant",
            {"promql": promql},
            "aggregate with sum/avg by (...) or topk, or add label matchers",
            lambda: t.prom_instant(b, promql),
        )

    @mcp.tool()
    def jaeger_search(
        service: str, errors_only: bool = True, lookback_minutes: int = 30, limit: int = 10
    ) -> str:
        """Search Jaeger for traces that include `service` in the last lookback_minutes (max
        360). errors_only=True keeps traces with error spans. limit max 20. Returns per trace:
        id, root service:operation, start, duration, span and error-span counts, services
        involved and the first error message. Unknown services list the valid names."""
        args = {
            "service": service,
            "errors_only": errors_only,
            "lookback_minutes": lookback_minutes,
            "limit": limit,
        }
        return call(
            "jaeger_search",
            args,
            "lower limit or lookback_minutes",
            lambda: t.jaeger_search(b, service, errors_only, lookback_minutes, limit),
        )

    @mcp.tool()
    def jaeger_trace(trace_id: str) -> str:
        """One trace as an indented span tree: service, operation, duration, ok/ERROR status
        and the error message where present. Capped at 150 spans."""
        return call(
            "jaeger_trace",
            {"trace_id": trace_id},
            "inspect a smaller trace, or use jaeger_search to pick one",
            lambda: t.jaeger_trace(b, trace_id),
        )

    @mcp.tool()
    def git_log(path: str = "platform/manifests", since_minutes: int = 120, limit: int = 20) -> str:
        """Commits touching `path` (default platform/manifests, the GitOps source of truth)
        in the last since_minutes, newest first, on the commit the cluster was synced from:
        sha, time, author, message and changed files. A change made with kubectl and never
        committed will NOT appear here; use git_diff_live to detect drift."""
        args = {"path": path, "since_minutes": since_minutes, "limit": limit}
        return call(
            "git_log",
            args,
            "lower limit or since_minutes, or a narrower path",
            lambda: t.git_log(b, path, since_minutes, limit),
        )

    @mcp.tool()
    def git_show(sha: str, path: str | None = None) -> str:
        """Header and diff of one commit (hex sha from git_log), optionally limited to `path`.
        Only readable repository paths are shown."""
        return call(
            "git_show",
            {"sha": sha, "path": path},
            "pass path to limit the diff",
            lambda: t.git_show(b, sha, path),
        )

    @mcp.tool()
    def git_diff_live(kind: str, name: str, namespace: str = ns_default) -> str:
        """Diff between the object as declared in Git (platform/manifests at the deployed
        commit) and the live object in the cluster ('-' git, '+' live). Shows out-of-band
        changes (drift) such as a kubectl patch that was never committed. API-server defaults
        are ignored. Kinds as in get_resource; Secrets refused."""
        args = {"kind": kind, "name": name, "namespace": namespace}
        return call(
            "git_diff_live",
            args,
            "diff a smaller object",
            lambda: t.git_diff_live(b, kind, name, namespace),
        )

    return mcp


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m mcp_read", description=__doc__)
    parser.add_argument("--http", action="store_true", help="serve streamable HTTP, not stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9097)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        backends = backends_from_env()
    except UnsafeConfiguration as exc:
        log.error("%s", exc)
        return 2
    if args.http:
        build_server(backends, host=args.host, port=args.port).run("streamable-http")
    else:
        build_server(backends).run("stdio")
    return 0
