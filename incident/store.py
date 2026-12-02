"""Files under runs/<incident_id>/ and the runs/incidents.jsonl index."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from incident.builder import validate_incident
from mcp_read.sanitize import scrub
from mcp_read.timeutil import iso
from verdict_common.ids import is_valid_id

log = logging.getLogger("incident")
_LOCK = threading.Lock()


def incident_dir(runs: Path, incident_id: str) -> Path:
    """runs/<incident_id>, only for opaque ``inc-<12 hex>`` ids (they are path components)."""
    if not (
        isinstance(incident_id, str) and incident_id.startswith("inc-") and is_valid_id(incident_id)
    ):
        raise ValueError(f"not an incident id: {incident_id!r}")
    folder = runs / incident_id
    if folder.resolve().parent != runs.resolve():
        raise ValueError(f"incident folder escapes runs/: {incident_id!r}")
    return folder


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, path.open("a") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")


def save_raw(runs: Path, incident_id: str, payload: Any) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = incident_dir(runs, incident_id) / "raw" / f"{stamp}.json"
    _atomic_write(path, json.dumps(scrub(payload), indent=2, sort_keys=True))
    return path


def save_unmatched(runs: Path, payload: Any) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = runs / "_receiver" / "unmatched" / f"{stamp}.json"
    _atomic_write(path, json.dumps(scrub(payload), indent=2, sort_keys=True))
    return path


def write_incident(
    runs: Path, incident: dict[str, Any], meta: dict[str, Any], incident_id: str
) -> Path | None:
    """Validate and write incident.json. On a schema failure write incident.invalid.json and
    the errors instead, log loudly, and return None so nothing downstream is notified."""
    folder = incident_dir(runs, incident_id)
    _atomic_write(folder / "build.json", json.dumps(meta, indent=2, sort_keys=True))
    errors = validate_incident(incident)
    try:
        encoded = json.dumps(incident, indent=2, allow_nan=False)  # strict JSON, like the run log
    except ValueError as exc:
        errors.append(f"<root>: not strict JSON (NaN or Infinity): {exc}")
        encoded = None
    if errors:
        _atomic_write(folder / "incident.invalid.json", json.dumps(incident, indent=2))
        _atomic_write(folder / "incident.invalid.error.txt", "\n".join(errors) + "\n")
        log.error(
            "INVALID INCIDENT %s: %d schema errors, NOT emitted; first: %s",
            incident_id,
            len(errors),
            errors[0],
        )
        return None
    path = folder / "incident.json"
    _atomic_write(path, encoded)
    return path


def append_index(runs: Path, incident_id: str, path: Path) -> None:
    _append(
        runs / "incidents.jsonl",
        {"incident_id": incident_id, "path": str(path), "created_at": iso(datetime.now(UTC))},
    )


def append_update(runs: Path, incident_id: str, kind: str, alert: dict[str, Any]) -> None:
    _append(
        incident_dir(runs, incident_id) / "updates.jsonl",
        {"ts": iso(datetime.now(UTC)), "kind": kind, "alert": alert},
    )


def write_alert_status(runs: Path, incident_id: str, alerts: dict[str, dict[str, Any]]) -> None:
    status = {
        key: {
            "name": a["name"],
            "fingerprint": a["fingerprint"],
            "status": a["status"],
            "starts_at": a["starts_at"],
            "ends_at": a["ends_at"],
            "update": bool(a.get("update")),
        }
        for key, a in alerts.items()
    }
    _atomic_write(
        incident_dir(runs, incident_id) / "alerts_status.json",
        json.dumps(status, indent=2, sort_keys=True),
    )
