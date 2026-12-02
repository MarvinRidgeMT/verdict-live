"""Read-only Kubernetes access over plain HTTP GETs.

This module only ever issues GET requests. It is shared by the verdict-read MCP server and the
incident builder, and both use the read-only ``verdict-reader`` service account.
"""

from __future__ import annotations

import re
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from mcp_read.httpread import bounded_get
from mcp_read.timeutil import age, iso, parse_ts

DEFAULT_TIMEOUT_S = 10.0

# kind -> (api prefix, plural, namespaced)
KINDS: dict[str, tuple[str, str, bool]] = {
    "Pod": ("/api/v1", "pods", True),
    "Service": ("/api/v1", "services", True),
    "Endpoints": ("/api/v1", "endpoints", True),
    "ConfigMap": ("/api/v1", "configmaps", True),
    "Node": ("/api/v1", "nodes", False),
    "Event": ("/api/v1", "events", True),
    "Deployment": ("/apis/apps/v1", "deployments", True),
    "ReplicaSet": ("/apis/apps/v1", "replicasets", True),
    "EndpointSlice": ("/apis/discovery.k8s.io/v1", "endpointslices", True),
    "NetworkPolicy": ("/apis/networking.k8s.io/v1", "networkpolicies", True),
}

# Kinds the agent may fetch with get_resource. Secrets are never in this list.
GET_RESOURCE_KINDS = (
    "Pod",
    "Deployment",
    "ReplicaSet",
    "Service",
    "Endpoints",
    "EndpointSlice",
    "ConfigMap",
    "NetworkPolicy",
    "Node",
)

_ALIASES = {
    "po": "Pod",
    "pod": "Pod",
    "pods": "Pod",
    "deploy": "Deployment",
    "deployment": "Deployment",
    "deployments": "Deployment",
    "rs": "ReplicaSet",
    "replicaset": "ReplicaSet",
    "replicasets": "ReplicaSet",
    "svc": "Service",
    "service": "Service",
    "services": "Service",
    "ep": "Endpoints",
    "endpoint": "Endpoints",
    "endpoints": "Endpoints",
    "endpointslice": "EndpointSlice",
    "endpointslices": "EndpointSlice",
    "cm": "ConfigMap",
    "configmap": "ConfigMap",
    "configmaps": "ConfigMap",
    "netpol": "NetworkPolicy",
    "networkpolicy": "NetworkPolicy",
    "networkpolicies": "NetworkPolicy",
    "no": "Node",
    "node": "Node",
    "nodes": "Node",
    "secret": "Secret",
    "secrets": "Secret",
}

_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
_NS_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


class KubeError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


class HttpSession(Protocol):
    """The subset of requests.Session we use (GET only). Tests pass a fake."""

    def get(
        self, url: str, params: Any = None, timeout: float | None = None, stream: bool = False
    ) -> Any: ...


def canonical_kind(kind: str) -> str:
    key = kind.strip()
    return _ALIASES.get(key.lower(), key)


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(f"invalid Kubernetes object name: {name!r}")
    return name


def validate_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not _NS_RE.match(namespace):
        raise ValueError(f"invalid namespace: {namespace!r}")
    return namespace


def resource_path(kind: str, namespace: str | None, name: str | None = None) -> str:
    prefix, plural, namespaced = KINDS[kind]
    parts = [prefix]
    if namespaced:
        parts.append(f"namespaces/{validate_namespace(namespace or '')}")
    parts.append(plural)
    if name is not None:
        parts.append(validate_name(name))
    return "/".join(parts)


@dataclass
class KubeReader:
    """GET-only client for the Kubernetes API."""

    base_url: str
    http: HttpSession
    timeout_s: float = DEFAULT_TIMEOUT_S

    def _get(self, path: str, params: dict[str, Any] | None) -> Any:
        resp = bounded_get(self.http, self.base_url.rstrip("/") + path, params, self.timeout_s)
        if resp.status_code >= 400:
            message = resp.text[:300]
            try:
                message = resp.json().get("message", message)
            except Exception:  # noqa: BLE001 - non-JSON error body
                pass
            raise KubeError(resp.status_code, message)
        return resp

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._get(path, params).json()

    def get_text(self, path: str, params: dict[str, Any] | None = None) -> str:
        return self._get(path, params).text

    # -- typed helpers -------------------------------------------------------------------------
    def get_object(self, kind: str, name: str, namespace: str | None) -> dict[str, Any]:
        return self.get_json(resource_path(kind, namespace, name))

    def list_objects(self, kind: str, namespace: str | None) -> list[dict[str, Any]]:
        return self.get_json(resource_path(kind, namespace)).get("items", [])

    def pod_logs(
        self,
        namespace: str,
        pod: str,
        container: str | None,
        since_s: int | None,
        tail: int | None,
        previous: bool,
        limit_bytes: int,
    ) -> str:
        params: dict[str, Any] = {"timestamps": "false", "limitBytes": str(limit_bytes)}
        if container:
            params["container"] = validate_name(container)
        if since_s:
            params["sinceSeconds"] = str(int(since_s))
        if tail is not None:
            params["tailLines"] = str(int(tail))
        if previous:
            params["previous"] = "true"
        return self.get_text(resource_path("Pod", namespace, pod) + "/log", params)


def reader_from_kubeconfig(path: str | Path, timeout_s: float = DEFAULT_TIMEOUT_S) -> KubeReader:
    """Build a KubeReader from a kubeconfig file (token or client-cert auth)."""
    import requests
    from kubernetes import client, config

    cfg = client.Configuration()
    config.load_kube_config(config_file=str(path), client_configuration=cfg, persist_config=False)
    session = requests.Session()
    token = (cfg.api_key or {}).get("authorization") or (cfg.api_key or {}).get("BearerToken")
    if token:
        prefix = (cfg.api_key_prefix or {}).get("authorization", "")
        session.headers["Authorization"] = (
            token if token.lower().startswith("bearer ") else f"{prefix or 'Bearer'} {token}"
        )
    session.verify = cfg.ssl_ca_cert if cfg.verify_ssl else False
    if cfg.cert_file:
        session.cert = (cfg.cert_file, cfg.key_file)
    return KubeReader(base_url=cfg.host, http=session, timeout_s=timeout_s)


FAILED_RECHECK_S = 30.0


class RefreshingKubeReader(KubeReader):
    """KubeReader for long-lived processes (the MCP server): P3's reader token lasts 24h and
    ``make kubeconfigs`` rewrites the file, so reload credentials whenever its mtime changes."""

    def __init__(
        self,
        path: str | Path,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        verify: Callable[[Path], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.timeout_s = timeout_s
        self.verify = verify
        self._mtime: float | None = None
        # (mtime, retry_after, error) of the last rejected file: not re-checked on every call.
        self._failed: tuple[float | None, float, Exception] | None = None
        self._reload()

    def _reload(self) -> None:
        """Load credentials when the file changed. ``verify`` (the read-only self-check) runs on
        a private snapshot of the file, and that same snapshot is what gets loaded, so a file
        swapped in between can't skip the check. If it fails, the old credentials are dropped
        and every call fails until the file changes (or ``FAILED_RECHECK_S`` passes)."""
        try:
            mtime: float | None = self.path.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if mtime is not None and mtime == self._mtime:
            return
        if self._failed and self._failed[0] == mtime and time.monotonic() < self._failed[1]:
            raise self._failed[2]
        self.base_url, self.http, self._mtime = "", None, None
        try:
            if mtime is None:
                if self.verify is None:
                    raise KubeError(0, f"kubeconfig not found: {self.path}")
                self.verify(self.path)  # raises its own "not found" refusal
            with tempfile.TemporaryDirectory(prefix="verdict-kubeconfig-") as tmp:
                snapshot = Path(tmp) / "kubeconfig"
                snapshot.write_bytes(self.path.read_bytes())
                snapshot.chmod(0o600)
                if self.verify is not None:
                    self.verify(snapshot)
                fresh = reader_from_kubeconfig(snapshot, self.timeout_s)
        except Exception as exc:
            self._failed = (mtime, time.monotonic() + FAILED_RECHECK_S, exc)
            raise
        self._failed = None
        self.base_url, self.http, self._mtime = fresh.base_url, fresh.http, mtime

    def _get(self, path: str, params: dict[str, Any] | None) -> Any:
        self._reload()
        return super()._get(path, params)


# -- views shared by the incident builder and the MCP tools --------------------------------------


def replicaset_owners(replicasets: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Map ReplicaSet name -> its controller owner {kind, name} (usually a Deployment)."""
    owners: dict[str, dict[str, str]] = {}
    for rs in replicasets:
        meta = rs.get("metadata", {})
        ref = _controller_ref(meta)
        owners[meta.get("name", "")] = (
            {"kind": ref["kind"], "name": ref["name"]}
            if ref
            else {"kind": "ReplicaSet", "name": meta.get("name", "")}
        )
    return owners


def _controller_ref(meta: dict[str, Any]) -> dict[str, Any] | None:
    refs = meta.get("ownerReferences") or []
    for ref in refs:
        if ref.get("controller"):
            return ref
    return refs[0] if refs else None


def pod_owner(pod: dict[str, Any], rs_owners: dict[str, dict[str, str]]) -> dict[str, str] | None:
    """Top-level owner of a pod (Pod -> ReplicaSet -> Deployment); None for a bare pod."""
    ref = _controller_ref(pod.get("metadata", {}))
    if not ref:
        return None
    if ref.get("kind") == "ReplicaSet":
        return rs_owners.get(ref.get("name", ""), {"kind": "ReplicaSet", "name": ref["name"]})
    return {"kind": ref.get("kind", ""), "name": ref.get("name", "")}


def _state(raw: dict[str, Any] | None) -> dict[str, Any]:
    """A Kubernetes ContainerState with its own field names (exitCode, finishedAt ...) and
    timestamps normalized. Terminated messages are dropped: with
    terminationMessagePolicy=FallbackToLogsOnError they hold log text, and incident.json carries
    log pointers only."""
    if not raw:
        return {}
    if "waiting" in raw and raw["waiting"] is not None:
        w = raw["waiting"]
        return {"waiting": {"reason": w.get("reason"), "message": _clip(w.get("message"))}}
    if "running" in raw and raw["running"] is not None:
        return {"running": {"startedAt": _ts(raw["running"].get("startedAt"))}}
    if "terminated" in raw and raw["terminated"] is not None:
        t = raw["terminated"]
        out = {
            "reason": t.get("reason"),
            "exitCode": t.get("exitCode"),
            "startedAt": _ts(t.get("startedAt")),
            "finishedAt": _ts(t.get("finishedAt")),
        }
        if t.get("signal") is not None:
            out["signal"] = t.get("signal")
        return {"terminated": out}
    return {}


def _ts(value: str | None) -> str | None:
    return iso(parse_ts(value))


def _clip(text: str | None, limit: int = 500) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def pod_containers(pod: dict[str, Any]) -> list[dict[str, Any]]:
    spec_by_name = {c.get("name"): c for c in pod.get("spec", {}).get("containers", [])}
    statuses = {s.get("name"): s for s in pod.get("status", {}).get("containerStatuses") or []}
    out = []
    for name, spec in spec_by_name.items():
        st = statuses.get(name, {})
        res = spec.get("resources") or {}
        out.append(
            {
                "name": name,
                "image": spec.get("image", ""),
                "ready": bool(st.get("ready", False)),
                "restart_count": int(st.get("restartCount", 0)),
                "state": _state(st.get("state")),
                "last_state": _state(st.get("lastState")),
                "resources": {
                    "requests": {k: str(v) for k, v in (res.get("requests") or {}).items()},
                    "limits": {k: str(v) for k, v in (res.get("limits") or {}).items()},
                },
            }
        )
    return out


def pod_ready(pod: dict[str, Any]) -> bool:
    for cond in pod.get("status", {}).get("conditions") or []:
        if cond.get("type") == "Ready":
            return cond.get("status") == "True"
    return False


def pod_status_reason(pod: dict[str, Any]) -> str:
    """kubectl-like STATUS column: a waiting/terminated reason if any, else the phase."""
    status = pod.get("status", {})
    if pod.get("metadata", {}).get("deletionTimestamp"):
        return "Terminating"
    for st in status.get("containerStatuses") or []:
        state = st.get("state") or {}
        if state.get("waiting", {}) and state["waiting"].get("reason"):
            return state["waiting"]["reason"]
        if state.get("terminated", {}) and state["terminated"].get("reason"):
            return state["terminated"]["reason"]
    return status.get("phase") or "Unknown"


POD_PHASES = ("Pending", "Running", "Succeeded", "Failed", "Unknown")


def pod_phase(pod: dict[str, Any]) -> str:
    phase = pod.get("status", {}).get("phase")
    return phase if phase in POD_PHASES else "Unknown"


def pod_summary(
    pod: dict[str, Any], rs_owners: dict[str, dict[str, str]], now: datetime | None = None
) -> dict[str, Any]:
    meta = pod.get("metadata", {})
    statuses = pod.get("status", {}).get("containerStatuses") or []
    total = len(pod.get("spec", {}).get("containers", []))
    ready = sum(1 for s in statuses if s.get("ready"))
    owner = pod_owner(pod, rs_owners)
    return {
        "name": meta.get("name", ""),
        "owner": f"{owner['kind']}/{owner['name']}" if owner else "-",
        "phase": pod_phase(pod),
        "status": pod_status_reason(pod),
        "ready": f"{ready}/{total}",
        "restarts": sum(int(s.get("restartCount", 0)) for s in statuses),
        "age": age(parse_ts(meta.get("creationTimestamp")), now),
        "node": pod.get("spec", {}).get("nodeName") or "-",
    }


def event_time(ev: dict[str, Any]) -> datetime | None:
    series = ev.get("series") or {}
    for value in (
        series.get("lastObservedTime"),
        ev.get("lastTimestamp"),
        ev.get("eventTime"),
        ev.get("firstTimestamp"),
        ev.get("metadata", {}).get("creationTimestamp"),
    ):
        ts = parse_ts(value)
        if ts is not None:
            return ts
    return None


def normalize_events(
    raw: list[dict[str, Any]],
    since: datetime | None = None,
    until: datetime | None = None,
    involved_object: str | None = None,
) -> list[dict[str, Any]]:
    """Filter to the time window, deduplicate (merging counts) and sort oldest first."""
    merged: dict[tuple, dict[str, Any]] = {}
    for ev in raw:
        ts = event_time(ev)
        if ts is None or (since and ts < since) or (until and ts > until):
            continue
        obj = ev.get("involvedObject") or ev.get("regarding") or {}
        ref = {
            "kind": obj.get("kind", ""),
            "name": obj.get("name", ""),
            "namespace": obj.get("namespace"),
        }
        if involved_object and not _matches_involved(ref, involved_object):
            continue
        count = int(ev.get("count") or (ev.get("series") or {}).get("count") or 1)
        message = _clip((ev.get("message") or ev.get("note") or "").strip(), 1000)
        key = (
            ev.get("type"),
            ev.get("reason"),
            ref["kind"],
            ref["name"],
            ref["namespace"],
            message,
        )
        if key in merged:
            cur = merged[key]
            cur["count"] += max(count, 1)
            cur["_ts"] = max(cur["_ts"], ts)
        else:
            merged[key] = {
                "_ts": ts,
                "type": ev.get("type") if ev.get("type") in ("Normal", "Warning") else "Normal",
                "reason": ev.get("reason") or "",
                "object": ref,
                "message": message,
                "count": max(count, 1),
            }
    out = sorted(merged.values(), key=lambda e: e["_ts"])
    return [{"ts": iso(e.pop("_ts")), **e} for e in out]


def _matches_involved(ref: dict[str, Any], query: str) -> bool:
    q = query.strip().lower()
    if "/" in q:
        kind, _, name = q.partition("/")
        return ref["kind"].lower() == canonical_kind(kind).lower() and ref["name"].lower() == name
    return q in ref["name"].lower()


def deployed_commit(kube: KubeReader, namespaces: list[str]) -> str | None:
    """The commit the cluster runs: the most common ``verdict/commit`` stamp that ``make sync``
    puts on every applied object, read from live Deployments."""
    stamps: Counter[str] = Counter()
    for ns in namespaces:
        for d in kube.list_objects("Deployment", ns):
            sha = (d.get("metadata", {}).get("annotations") or {}).get("verdict/commit")
            if sha:
                stamps[sha] += 1
    return stamps.most_common(1)[0][0] if stamps else None
