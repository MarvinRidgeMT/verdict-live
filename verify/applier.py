"""Writes to the cluster, as a chosen identity. `identity=None` is the admin context (undo,
our own platform action); "patcher"/"baseline" use the agent's kubeconfig so the API
server enforces RBAC on every fix, not our good behaviour."""

from __future__ import annotations

import json
from typing import Any, Protocol

from verify.config import FIELD_MANAGER
from verify.gitops import ObjKey
from verify.kube import Kube


class Applier(Protocol):
    def patch(self, key: ObjKey, patch: dict[str, Any], identity: str | None) -> None: ...

    def server_side_apply(self, obj: dict[str, Any], identity: str | None) -> None: ...


class KubectlApplier:
    def patch(self, key: ObjKey, patch: dict[str, Any], identity: str | None) -> None:
        kind, namespace, name = key
        Kube(identity).run(
            [
                "patch",
                kind.lower(),
                name,
                "-n",
                namespace,
                "--type",
                "strategic",
                "-p",
                json.dumps(patch),
            ]
        )

    def server_side_apply(self, obj: dict[str, Any], identity: str | None) -> None:
        Kube(identity).run(
            [
                "apply",
                "--server-side",
                "--force-conflicts",
                f"--field-manager={FIELD_MANAGER}",
                "-f",
                "-",
            ],
            stdin=json.dumps(obj),
        )
