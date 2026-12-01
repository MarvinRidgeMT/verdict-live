"""Receiver settings from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mcp_read.paths import REPO_ROOT, runs_dir

log = logging.getLogger("incident")


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        log.error("%s is not a number; using %s", name, default)
        return default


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
    jaeger_url: str = "http://localhost:16686"
    context: str = "kind-verdict"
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
            jaeger_url=env.get("VERDICT_JAEGER_URL", "http://localhost:16686"),
            context=env.get("VERDICT_CLUSTER_CONTEXT", "kind-verdict"),
            namespace=env.get("VERDICT_NAMESPACE", "boutique"),
            webhook_token=env.get("INCIDENT_WEBHOOK_TOKEN") or None,
        )
