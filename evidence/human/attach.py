"""Drop human files (chat thread, screenshots, voice notes) into runs/<incident_id>/human/.

Every attached file is recorded in ``manifest.json`` with its SHA-256, so later steps can cache
model calls by content and reports can prove which bytes they read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "0.1"
MANIFEST = "manifest.json"
INCIDENT_ID = re.compile(r"^inc-[0-9a-f]{12}$")
KINDS: dict[str, tuple[str, ...]] = {
    "thread": (".jsonl",),
    "image": (".png", ".jpg", ".jpeg"),
    "audio": (".m4a", ".wav", ".mp3"),
}
REPO_ROOT = Path(__file__).resolve().parents[2]


class AttachError(ValueError):
    """The file or incident id can't be attached."""


def runs_root() -> Path:
    """``VERDICT_RUNS_DIR`` or ``<repo>/runs`` (same convention as mcp_read.paths.runs_dir)."""
    return Path(os.environ.get("VERDICT_RUNS_DIR", REPO_ROOT / "runs"))


def iso_z(moment: datetime) -> str:
    """UTC ISO-8601 with a Z suffix and whole seconds."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    """Parse an ISO-8601 timestamp; naive values are rejected (no guessing a time zone)."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise AttachError(f"timestamp {text!r} has no time zone; add Z or an offset")
    return moment


def check_incident_id(incident_id: str) -> str:
    if not isinstance(incident_id, str) or not INCIDENT_ID.fullmatch(incident_id):
        raise AttachError(f"invalid incident id {incident_id!r}; expected inc-<12 hex>")
    return incident_id


def kind_of(path: Path) -> str:
    suffix = path.suffix.lower()
    for kind, suffixes in KINDS.items():
        if suffix in suffixes:
            return kind
    allowed = ", ".join(s for group in KINDS.values() for s in group)
    raise AttachError(f"unsupported extension {suffix!r} for {path.name}; use one of {allowed}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_dir(incident_id: str, runs_dir: Path | None = None) -> Path:
    return (runs_dir or runs_root()) / check_incident_id(incident_id) / "human"


def load_manifest(folder: Path) -> dict[str, Any]:
    path = folder / MANIFEST
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "incident_id": folder.parent.name, "files": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(folder: Path, manifest: dict[str, Any]) -> None:
    tmp = folder / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, folder / MANIFEST)


def _free_name(folder: Path, name: str, taken: set[str]) -> str:
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, n = name, 1
    while candidate in taken or (folder / candidate).exists():
        n += 1
        candidate = f"{stem}-{n}{suffix}"
    return candidate


def attach(
    incident_id: str,
    path: Path,
    *,
    runs_dir: Path | None = None,
    recorded_at: str | None = None,
    author: str | None = None,
    tz: str | None = None,
) -> dict[str, Any]:
    """Copy ``path`` into the incident's human folder and return its manifest entry.

    Attaching the same bytes twice is a no-op. A different file with a name already in use gets
    a ``-2``, ``-3`` ... suffix. ``recorded_at`` defaults to the file's modification time.
    """
    folder = human_dir(incident_id, runs_dir)
    src = Path(path)
    if not src.is_file():
        raise AttachError(f"file not found: {src}")
    kind = kind_of(src)
    sha = sha256_file(src)
    manifest = load_manifest(folder)
    for entry in manifest["files"]:
        if entry["sha256"] == sha:
            return entry
    when = (
        parse_iso(recorded_at) if recorded_at else datetime.fromtimestamp(src.stat().st_mtime, UTC)
    )
    folder.mkdir(parents=True, exist_ok=True)
    name = _free_name(folder, src.name, {e["name"] for e in manifest["files"]})
    shutil.copyfile(src, folder / name)
    entry = {
        "name": name,
        "kind": kind,
        "sha256": sha,
        "bytes": src.stat().st_size,
        "added_at": iso_z(datetime.now(UTC)),
        "recorded_at": iso_z(when),
        "author": author,
        "tz": tz,
    }
    updated = {**manifest, "incident_id": incident_id, "files": [*manifest["files"], entry]}
    _write_manifest(folder, updated)
    return entry
