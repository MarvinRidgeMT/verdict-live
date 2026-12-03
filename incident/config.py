"""Receiver settings from environment variables."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mcp_read.paths import REPO_ROOT, runs_dir
from verdict_common.cluster import host_port, kube_context

log = logging.getLogger("incident")


MAX_SECONDS = 86_400.0  # no timing setting needs more than a day


def _float(name: str, default: float) -> float:
    """A finite number of seconds in 0..MAX_SECONDS, else the default (logged)."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and 0 <= value <= MAX_SECONDS):
        log.error(
            "%s=%r is not a number of seconds in 0..%d; using %s", name, raw, MAX_SECONDS, default
        )
        return default
    return value


def parse_subscribers(raw: str) -> tuple[str, ...]:
    urls = []
    for item in (u.strip() for u in raw.split(",")):
        if not item:
            continue
        if urlparse(item).scheme in ("http", "https") and urlparse(item).netloc:
            urls.append(item)
        else:
            log.error("ignoring INCIDENT_SUBSCRIBERS entry that is not an http(s) URL: %r", item)
    return tuple(urls)


@dataclass(frozen=True)
class Settings:
    settle_s: float = 30.0
    update_window_s: float = 600.0
    subscribers: tuple[str, ...] = ()
    runs_dir: Path = field(default_factory=runs_dir)
    repo_root: Path = REPO_ROOT
    reader_kubeconfig: Path = REPO_ROOT / ".secrets" / "reader.kubeconfig"
    jaeger_url: str = field(default_factory=lambda: f"http://localhost:{host_port('jaeger')}")
    prom_url: str = field(default_factory=lambda: f"http://localhost:{host_port('prometheus')}")
    context: str = field(default_factory=kube_context)  # kind-verdict, or this slot's
    namespace: str = "boutique"
    webhook_token: str | None = None
    max_alerts: int = 200
    max_body_bytes: int = 1_048_576  # Alertmanager batches are a few KB; refuse anything huge
    max_concurrent_builds: int = 2
    poll_s: float = 0.5
    notify_timeout_s: float = 2.0

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        return cls(
            settle_s=_float("INCIDENT_SETTLE_S", 30.0),
            update_window_s=_float("INCIDENT_UPDATE_WINDOW_S", 600.0),
            subscribers=parse_subscribers(env.get("INCIDENT_SUBSCRIBERS", "")),
            runs_dir=runs_dir(),
            repo_root=Path(env.get("VERDICT_REPO_ROOT", REPO_ROOT)),
            reader_kubeconfig=Path(
                env.get("VERDICT_READER_KUBECONFIG", REPO_ROOT / ".secrets" / "reader.kubeconfig")
            ),
            jaeger_url=env.get("VERDICT_JAEGER_URL", f"http://localhost:{host_port('jaeger')}"),
            prom_url=env.get("VERDICT_PROM_URL", f"http://localhost:{host_port('prometheus')}"),
            context=env.get("VERDICT_CLUSTER_CONTEXT", kube_context()),
            namespace=env.get("VERDICT_NAMESPACE", "boutique"),
            webhook_token=env.get("INCIDENT_WEBHOOK_TOKEN") or None,
        )
