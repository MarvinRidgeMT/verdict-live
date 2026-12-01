"""Fire-and-forget notification of incident subscribers (Abhinav's and Sid's services).

This is the only module in incident/ that sends a POST, and it never talks to the cluster.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from urllib.parse import urlsplit

import requests

log = logging.getLogger("incident")


def redact(url: str) -> str:
    """scheme://host only: no credentials, port, path, query or fragment in logs."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or "?"
    except ValueError:
        return "<unparseable subscriber URL>"
    if ":" in host:  # IPv6
        host = f"[{host}]"
    return f"{parts.scheme or '?'}://{host}"


def _post(url: str, body: dict[str, str], timeout_s: float) -> None:
    who, iid = redact(url), body["incident_id"]
    try:
        resp = requests.post(url, json=body, timeout=timeout_s)
    except requests.RequestException as exc:
        log.warning("subscriber %s not notified about %s: %s", who, iid, type(exc).__name__)
        return
    if 200 <= resp.status_code < 300:
        log.info("notified %s about %s: HTTP %s", who, iid, resp.status_code)
    else:
        log.warning("subscriber %s rejected %s: HTTP %s", who, iid, resp.status_code)


def notify(
    incident_id: str, path: Path, subscribers: tuple[str, ...], timeout_s: float = 2.0
) -> list[threading.Thread]:
    body = {"incident_id": incident_id, "path": str(path)}
    threads = []
    for url in subscribers:
        thread = threading.Thread(
            target=_post, args=(url, body, timeout_s), daemon=True, name=f"notify-{incident_id}"
        )
        thread.start()
        threads.append(thread)
    return threads
