"""kubectl wrapper for the admin context. The engine only calls the methods on `Kube`;
unit tests pass a fake with the same methods.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Protocol

from faults.model import Target
from faults.ops import Op

CONTEXT = "kind-verdict"
_STRIP_META = ("resourceVersion", "uid", "creationTimestamp", "generation", "managedFields",
               "selfLink")


class Kube(Protocol):
    def get(self, target: Target) -> dict[str, Any] | None: ...
    def patch_json(self, target: Target, ops: list[Op]) -> None: ...
    def create(self, doc: dict[str, Any]) -> None: ...
    def replace(self, doc: dict[str, Any]) -> None: ...
    def delete(self, target: Target) -> None: ...
    def rollout_restart(self, target: Target) -> None: ...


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

    def _run(self, args: list[str], stdin: str | None = None, check: bool = True
             ) -> subprocess.CompletedProcess[str]:
        cmd = ["kubectl", "--context", self.context]
        if self.kubeconfig:
            cmd += ["--kubeconfig", self.kubeconfig]
        proc = subprocess.run(cmd + args, input=stdin, capture_output=True, text=True,
                              timeout=120)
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
