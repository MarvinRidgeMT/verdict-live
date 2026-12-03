"""Read-only live reads for Tier 0 (`kubectl get -o json`), each logged with an evidence id.

Uses the agent's KUBECONFIG (the pipeline gives it the patcher or reader account) and refuses
any context that isn't ours, so a stray kubeconfig can't point Tier 0 at another cluster.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from typing import Any

from agent.runlog import RunLogger
from verdict_common.cluster import kube_context

# The admin context is this checkout's cluster slot only (kind-verdict by default).
ALLOWED_CONTEXTS = frozenset({kube_context(), "verdict-reader", "verdict-patcher"})
KINDS = frozenset({"Deployment", "Service", "Pod", "Endpoints"})
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
Runner = Callable[[list[str]], str]


class LiveError(RuntimeError):
    pass


def _kubectl(args: list[str]) -> str:
    try:
        return subprocess.run(
            ["kubectl", *args], check=True, capture_output=True, text=True, timeout=20
        ).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise LiveError(f"kubectl {args[0]} failed") from exc


class LiveReader:
    def __init__(self, run_log: RunLogger, runner: Runner = _kubectl) -> None:
        self.run_log, self.runner, self._checked = run_log, runner, False

    def _check_context(self) -> None:
        if not self._checked:
            ctx = self.runner(["config", "current-context"]).strip()
            if ctx not in ALLOWED_CONTEXTS:
                raise LiveError(f"refusing kube context {ctx!r}")
            self._checked = True

    def get(self, kind: str, name: str, namespace: str) -> tuple[dict[str, Any], str]:
        if kind not in KINDS or not DNS_LABEL.match(name) or not DNS_LABEL.match(namespace):
            raise LiveError(f"refusing to read {kind}/{namespace}/{name}")
        t0 = time.monotonic()
        args = {"kind": kind, "name": name, "namespace": namespace}
        try:
            self._check_context()
            obj = json.loads(
                self.runner(["get", kind.lower(), name, "-n", namespace, "-o", "json"])
            )
        except (LiveError, json.JSONDecodeError) as exc:
            self.run_log.log(
                component="tier0.live",
                tier="0",
                ok=False,
                tool="kubectl_get",
                args=args,
                result_summary=f"live read failed: {exc}"[:300],
            )
            raise LiveError(str(exc)) from exc
        ev = self.run_log.log(
            component="tier0.live",
            tier="0",
            ok=True,
            tool="kubectl_get",
            args=args,
            latency_ms=round((time.monotonic() - t0) * 1000, 1),
            result_summary=f"read {kind}/{name}",
        )
        return obj, ev
