"""Thin kubectl wrapper. Admin reads always pin --context kind-verdict; agent identities
use their own kubeconfig so RBAC is enforced by the API server, not by us.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from verify.config import ADMIN_CONTEXT, kubeconfig_for

KUBECTL_TIMEOUT_S = 60


_PAYLOAD_FLAGS = ("-p", "--patch", "--overrides")
REDACTED = "<redacted>"


def redact_args(args: list[str]) -> list[str]:
    """kubectl args without payloads: patch bodies hold ConfigMap and env values."""
    out: list[str] = []
    hide_next = False
    for arg in args:
        if hide_next:
            out.append(REDACTED)
            hide_next = False
        elif arg in _PAYLOAD_FLAGS:
            out.append(arg)
            hide_next = True
        elif any(arg.startswith(f"{flag}=") for flag in _PAYLOAD_FLAGS):
            out.append(f"{arg.split('=', 1)[0]}={REDACTED}")
        elif arg.lstrip().startswith(("{", "[")):
            out.append(REDACTED)
        else:
            out.append(arg)
    return out


class KubeError(RuntimeError):
    def __init__(self, args: list[str], returncode: int, stderr: str) -> None:
        shown = " ".join(redact_args(args))
        super().__init__(f"kubectl {shown} failed ({returncode}): {stderr.strip()}")
        self.kubectl_args = args
        self.returncode = returncode
        self.stderr = stderr

    @property
    def forbidden(self) -> bool:
        return "forbidden" in self.stderr.lower()


@dataclass(frozen=True)
class KubeOutput:
    returncode: int
    stdout: str
    stderr: str


class KubeReader(Protocol):
    def get_json(self, args: list[str]) -> dict[str, Any]: ...


class Kube:
    """kubectl as one identity: the admin context (identity=None) or an RBAC account."""

    def __init__(self, identity: str | None = None, kubeconfig: Path | None = None) -> None:
        self.identity = identity or "admin"
        if identity is None and kubeconfig is None:
            self._base = ["kubectl", "--context", ADMIN_CONTEXT]
        else:
            path = kubeconfig or kubeconfig_for(identity or "")
            if not path.exists():
                raise FileNotFoundError(f"{path} is missing; run `make kubeconfigs`")
            self._base = ["kubectl", "--kubeconfig", str(path)]

    def run(self, args: list[str], stdin: str | None = None, check: bool = True) -> KubeOutput:
        try:
            proc = subprocess.run(
                [*self._base, *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=KUBECTL_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # Never str(exc): it repeats the full command line, patch body included.
            raise KubeError(args, -1, f"timed out after {KUBECTL_TIMEOUT_S}s") from exc
        except OSError as exc:
            raise KubeError(args, -1, f"could not run kubectl: {exc.strerror}") from exc
        out = KubeOutput(proc.returncode, proc.stdout, proc.stderr)
        if check and proc.returncode != 0:
            raise KubeError(args, proc.returncode, proc.stderr)
        return out

    def get_json(self, args: list[str]) -> dict[str, Any]:
        return json.loads(self.run([*args, "-o", "json"]).stdout)


def list_items(kube: KubeReader, resource: str, namespace: str | None) -> list[dict[str, Any]]:
    scope = ["-n", namespace] if namespace else ["-A"]
    return kube.get_json(["get", resource, *scope]).get("items", [])


def get_object(kube: KubeReader, kind: str, namespace: str, name: str) -> dict[str, Any] | None:
    try:
        return kube.get_json(["get", kind.lower(), name, "-n", namespace])
    except KubeError as exc:
        if "notfound" in exc.stderr.replace(" ", "").lower():
            return None
        raise
