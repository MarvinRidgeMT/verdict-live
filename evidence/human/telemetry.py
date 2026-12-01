"""Read-only telemetry for claim checks: Prometheus ranges and Kubernetes objects.

``LiveProm`` mirrors ``mcp_read.prom.PromClient.range_query`` (verdict-read, PR #12); swap to it
once that merges so the agent, the baseline and this lane share one reader. ``LiveKube`` runs
``kubectl get`` pinned to ``kind-verdict`` (or ``VERDICT_READER_KUBECONFIG``, the verdict-reader
account) and never writes. ``Recorder``/``Replay`` save and serve exact responses so checks run
offline in tests on real recorded data.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import requests

from verdict_common.runlog import args_digest

PROM_TIMEOUT_S = 10.0
KUBECTL_TIMEOUT_S = 30
CONTEXT = "kind-verdict"
KINDS = ("pods", "replicasets", "deployments", "events", "configmaps")


class Prom(Protocol):
    def range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]: ...


class Kube(Protocol):
    def get(self, kind: str, namespace: str) -> list[dict]: ...


class LiveProm:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or os.environ.get("VERDICT_PROM_URL", "http://127.0.0.1:9090")

    def range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]:
        resp = requests.get(
            self.base_url.rstrip("/") + "/api/v1/query_range",
            params={
                "query": promql,
                "start": f"{start.timestamp():.3f}",
                "end": f"{end.timestamp():.3f}",
                "step": str(int(step_s)),
                "timeout": f"{int(PROM_TIMEOUT_S)}s",
            },
            timeout=PROM_TIMEOUT_S,
        )
        try:
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Prometheus returned HTTP {resp.status_code}") from exc
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {body.get('errorType')}: {body.get('error')}")
        return body["data"]["result"]


class LiveKube:
    def __init__(self, kubeconfig: str | None = None) -> None:
        self.kubeconfig = kubeconfig or os.environ.get("VERDICT_READER_KUBECONFIG")

    def get(self, kind: str, namespace: str) -> list[dict]:
        if kind not in KINDS:
            raise ValueError(f"kind {kind!r} not readable here (allowed: {', '.join(KINDS)})")
        cmd = ["kubectl", "get", kind, "-n", namespace, "-o", "json", "--show-managed-fields"]
        cmd += ["--context", CONTEXT]
        if self.kubeconfig:
            cmd += ["--kubeconfig", self.kubeconfig]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S, check=False
        )
        if proc.returncode != 0:
            raise RuntimeError(f"kubectl get {kind} failed: {proc.stderr.strip()[:200]}")
        return json.loads(proc.stdout).get("items", [])


def _key(*args: Any) -> str:
    return args_digest([str(a) if isinstance(a, datetime) else a for a in args])


class _Store:
    _lock = threading.Lock()

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, key: str, args: list[Any], value: Any) -> None:
        with self._lock:
            data = self.load()
            data[key] = {"args": args, "response": value}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")


class Recorder:
    """Wraps a live Prom or Kube and saves every response to ``path``."""

    def __init__(self, inner: Any, path: Path) -> None:
        self.inner, self.store = inner, _Store(path)

    def range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]:
        value = self.inner.range(promql, start, end, step_s)
        args = ["range", promql, str(start), str(end), step_s]
        self.store.save(_key(*args), args, value)
        return value

    def get(self, kind: str, namespace: str) -> list[dict]:
        value = self.inner.get(kind, namespace)
        args = ["get", kind, namespace]
        self.store.save(_key(*args), args, value)
        return value


class Replay:
    """Serves responses saved by ``Recorder``; a miss raises KeyError naming the call."""

    def __init__(self, path: Path) -> None:
        self.data = _Store(path).load()

    def _get(self, *args: Any) -> list[dict]:
        key = _key(*args)
        if key not in self.data:
            raise KeyError(f"no recorded response for {list(map(str, args))}")
        return self.data[key]["response"]

    def range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]:
        return self._get("range", promql, str(start), str(end), step_s)

    def get(self, kind: str, namespace: str) -> list[dict]:
        return self._get("get", kind, namespace)


def load_incident(path: Path) -> dict | None:
    """incident.json (contracts/incident.schema.json), or None when the folder has none."""
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
