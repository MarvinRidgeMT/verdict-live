"""Fire-and-forget notification of incident subscribers (Abhinav's and Sid's services).

This is the only module in incident/ that sends a POST, and it never talks to the cluster.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import requests

log = logging.getLogger("incident")


def _post(url: str, body: dict[str, str], timeout_s: float) -> None:
    try:
        resp = requests.post(url, json=body, timeout=timeout_s)
        log.info("notified %s about %s: HTTP %s", url, body["incident_id"], resp.status_code)
    except requests.RequestException as exc:
        log.warning("subscriber %s not notified about %s: %s", url, body["incident_id"], exc)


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
