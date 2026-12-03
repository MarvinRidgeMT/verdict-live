"""kubectl wrapper for the admin context. The engine only calls the methods on `Kube`;
unit tests pass a fake with the same methods.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Protocol

from faults.model import Target
from faults.ops import Op
from verdict_common.cluster import kube_context

CONTEXT = kube_context()  # kind-verdict, or this checkout's cluster slot
_STRIP_META = (
    "resourceVersion",
    "uid",
    "creationTimestamp",
    "generation",
    "managedFields",
    "selfLink",
)


class Kube(Protocol):
    def get(self, target: Target) -> dict[str, Any] | None: ...
    def patch_json(self, target: Target, ops: list[Op]) -> None: ...
    def create(self, doc: dict[str, Any]) -> None: ...
    def replace(self, doc: dict[str, Any]) -> None: ...
    def delete(self, target: Target) -> None: ...
    def rollout_restart(self, target: Target) -> None: ...
    def list_objects(self, namespace: str) -> list[dict[str, Any]]: ...
    def drop_foreign_owners(self, target: Target) -> None: ...


# The kinds the agent and the baseline may change (patcher RBAC), so the kinds a run can dirty.
SCOPE_KINDS = ("Deployment", "Service", "ConfigMap", "NetworkPolicy")
# Created and owned by Kubernetes itself, never by Git.
SYSTEM_OBJECTS = (("ConfigMap", "kube-root-ca.crt"),)


SYNC_MANAGER = "verdict-sync"


def foreign_owners_dropped(managed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only make sync's apply entry and status owners (controllers, kubelet).

    Server-side apply removes a field only if `verdict-sync` owns it alone. `kubectl
    replace`/`patch` (our clear, a drift, the agent's fixes) leave co-owner entries behind.
    Resetting managedFields to `[{}]` doesn't help either: the next apply then hands every
    existing field to a synthetic `before-first-apply` owner. Dropping the other entries
    leaves Git the sole owner of the fields it sets.
    """
    return [
        m
        for m in managed
        if (m.get("manager") == SYNC_MANAGER and m.get("operation") == "Apply")
        or m.get("subresource") == "status"
    ]


class KubeError(RuntimeError):
    pass


def restorable(obj: dict[str, Any]) -> dict[str, Any]:
    """A copy of a live object that `kubectl replace` accepts as the desired state."""
    meta = {k: v for k, v in obj.get("metadata", {}).items() if k not in _STRIP_META}
    return {k: v for k, v in obj.items() if k not in ("status", "metadata")} | {"metadata": meta}


class KubectlKube:
    def __init__(self, context: str = CONTEXT, kubeconfig: str | None = None):
        self.context = context
        self.kubeconfig = kubeconfig

    def _run(
        self, args: list[str], stdin: str | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["kubectl", "--context", self.context]
        if self.kubeconfig:
            cmd += ["--kubeconfig", self.kubeconfig]
        proc = subprocess.run(cmd + args, input=stdin, capture_output=True, text=True, timeout=120)
        if check and proc.returncode != 0:
            raise KubeError(f"kubectl {' '.join(args[:3])} failed: {proc.stderr.strip()}")
        return proc

    @staticmethod
    def _obj(target: Target) -> list[str]:
        return ["-n", target.namespace, f"{target.kind.lower()}/{target.name}"]

    def get(self, target: Target) -> dict[str, Any] | None:
        proc = self._run(["get", "-o", "json", *self._obj(target)], check=False)
        if proc.returncode != 0:
            if "NotFound" in proc.stderr or "not found" in proc.stderr:
                return None
            raise KubeError(proc.stderr.strip())
        return json.loads(proc.stdout)

    def patch_json(self, target: Target, ops: list[Op]) -> None:
        self._run(["patch", *self._obj(target), "--type=json", "-p", json.dumps(ops)])

    def create(self, doc: dict[str, Any]) -> None:
        # `create`, not `apply`: client-side apply would add a last-applied annotation.
        self._run(["create", "-f", "-"], stdin=json.dumps(doc))

    def replace(self, doc: dict[str, Any]) -> None:
        self._run(["replace", "-f", "-"], stdin=json.dumps(doc))

    def delete(self, target: Target) -> None:
        self._run(["delete", "--ignore-not-found", *self._obj(target)])

    def rollout_restart(self, target: Target) -> None:
        self._run(["rollout", "restart", *self._obj(target)])

    def list_objects(self, namespace: str) -> list[dict[str, Any]]:
        kinds = ",".join(k.lower() for k in SCOPE_KINDS)
        proc = self._run(["get", kinds, "-n", namespace, "-o", "json"])
        items = json.loads(proc.stdout).get("items", [])
        return [o for o in items if (o.get("kind"), o["metadata"]["name"]) not in SYSTEM_OBJECTS]

    def drop_foreign_owners(self, target: Target) -> None:
        obj = self._run(["get", "-o", "json", "--show-managed-fields", *self._obj(target)])
        managed = json.loads(obj.stdout)["metadata"].get("managedFields") or []
        kept = foreign_owners_dropped(managed)
        if len(kept) == len(managed) or not kept:
            return  # nothing to drop, or nothing of ours to keep (never write an empty list)
        patch = [{"op": "replace", "path": "/metadata/managedFields", "value": kept}]
        self._run(["patch", *self._obj(target), "--type=json", "-p", json.dumps(patch)])
