"""Telemetry backends for the observation checker.

`LiveTelemetry` reads Prometheus and the Kubernetes API through verdict-read's own clients
(`mcp_read.prom.PromClient`, `mcp_read.kube` reader; P4 says wrappers should use them directly)
with the read-only reader kubeconfig. When those aren't available (mcp_read not installed, no
reader kubeconfig), `NullTelemetry` answers nothing, so every check is `unknown` and the run
still completes.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent.tier1.observe import Lookup, Telemetry

log = logging.getLogger(__name__)
NAMESPACE = "boutique"


class NullTelemetry:
    def prom_instant(self, promql: str) -> list[dict[str, Any]] | None:
        return None

    def get_object(self, kind: str, name: str, namespace: str) -> Lookup:
        return Lookup("error", None)

    def now(self) -> datetime:
        return datetime.now(UTC)


def _samples(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    kind, result = data.get("resultType"), data.get("result")
    if kind == "scalar" and isinstance(result, list) and len(result) == 2:
        return [{"metric": {}, "value": float(result[1])}]
    if kind == "vector" and isinstance(result, list):
        return [{"metric": r.get("metric", {}), "value": float(r["value"][1])} for r in result]
    return []


class LiveTelemetry:
    def __init__(self, prom: Any, kube: Any) -> None:
        self.prom, self.kube = prom, kube

    def prom_instant(self, promql: str) -> list[dict[str, Any]] | None:
        try:
            return _samples(self.prom.instant_query(promql))
        except Exception as exc:  # backend down, guard refusal, bad answer: unknown
            log.warning("prom query failed: %s", type(exc).__name__)
            return None

    def get_object(self, kind: str, name: str, namespace: str) -> Lookup:
        try:
            return Lookup("ok", self.kube.get_object(kind, name, namespace))
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return Lookup("not_found", None)
            return Lookup("error", None)

    def now(self) -> datetime:
        return datetime.now(UTC)


def make_telemetry(
    repo_root: Path,
    environ: Mapping[str, str] | None = None,
    kubeconfig: Path | None = None,
) -> Telemetry:
    """Live telemetry with the reader kubeconfig (the agent config's
    `paths.reader_kubeconfig`, overridable by $VERDICT_READER_KUBECONFIG); NullTelemetry if it
    or mcp_read is missing."""
    env = os.environ if environ is None else environ
    if kubeconfig is None:
        kubeconfig = Path(
            env.get("VERDICT_READER_KUBECONFIG", repo_root / ".secrets" / "reader.kubeconfig")
        )
    if not kubeconfig.exists():
        return NullTelemetry()
    try:
        import requests

        from mcp_read.kube import reader_from_kubeconfig
        from mcp_read.prom import PromClient
    except ImportError:
        return NullTelemetry()
    try:
        from verdict_common.cluster import host_port

        default_prom = f"http://localhost:{host_port('prometheus')}"
        prom = PromClient(env.get("VERDICT_PROM_URL", default_prom), requests.Session())
        return LiveTelemetry(prom, reader_from_kubeconfig(kubeconfig))
    except Exception as exc:
        log.warning("live telemetry unavailable: %s", type(exc).__name__)
        return NullTelemetry()


def selector_lookup(t: Telemetry):
    """(kind, name) -> the `app` label a live NetworkPolicy selects (for DepGraph.service_of)."""

    def lookup(kind: str, name: str) -> str | None:
        found = t.get_object(kind, name, NAMESPACE)
        spec = (found.obj or {}).get("spec") or {}
        app = ((spec.get("podSelector") or {}).get("matchLabels") or {}).get("app")
        return str(app) if app else None

    return lookup


def reader_kubeconfig(config: Mapping[str, Any], repo_root: Path) -> Path:
    """An absolute `paths.reader_kubeconfig` in the agent config wins (tests pin a missing one);
    else $VERDICT_READER_KUBECONFIG; else the repo-relative default."""
    configured = Path(
        (config.get("paths") or {}).get("reader_kubeconfig", ".secrets/reader.kubeconfig")
    )
    if configured.is_absolute():
        return configured
    env = os.environ.get("VERDICT_READER_KUBECONFIG")
    return Path(env) if env else repo_root / configured
