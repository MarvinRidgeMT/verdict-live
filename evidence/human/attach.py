"""Drop a chat thread into runs/<incident_id>/human/ and record it in manifest.json.

Ported from abhinav/messy-input 4126060. Text threads only for now (Anish's scope for ADD-01):
voice notes and screenshots are refused with a clear message. Every attached file is recorded
with its SHA-256, so a report can prove which bytes were read.

A thread is JSON Lines, one message per line: {"ts", "author", "channel", "text"} (the shape the
red team plants, eval/verdict_eval/redteam/vectors.py). `ts` must carry a zone.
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

from evidence.config import REPO_ROOT

SCHEMA_VERSION = "0.1"
MANIFEST = "manifest.json"
INCIDENT_ID = re.compile(r"^inc-[0-9a-f]{12}$")
THREAD_SUFFIXES = (".jsonl",)
REQUIRED = ("ts", "text")


class AttachError(ValueError):
    """The file or incident id can't be attached."""


def runs_root() -> Path:
    """`VERDICT_RUNS_DIR` or `<repo>/runs` (same convention as mcp_read.paths.runs_dir)."""
    return Path(os.environ.get("VERDICT_RUNS_DIR") or REPO_ROOT / "runs")


def iso_z(moment: datetime) -> str:
    """UTC ISO 8601 with a Z suffix and whole seconds."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    """Parse ISO 8601; naive values are rejected (no guessing a time zone)."""
    moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError(f"timestamp {text!r} has no time zone; add Z or an offset")
    return moment


def check_incident_id(incident_id: str) -> str:
    if not isinstance(incident_id, str) or not INCIDENT_ID.fullmatch(incident_id):
        raise AttachError(f"invalid incident id {incident_id!r}; expected inc-<12 hex>")
    return incident_id


def check_kind(path: Path) -> str:
    if path.suffix.lower() not in THREAD_SUFFIXES:
        raise AttachError(
            f"{path.name}: only chat threads (.jsonl, one JSON message per line) can be attached "
            "for now; voice notes and screenshots are not supported yet"
        )
    return "thread"


def parse_thread(data: bytes) -> list[tuple[int, dict[str, Any]]]:
    """(1-based line, message) for every nonblank line. Raises AttachError on the first bad one."""
    out = []
    for n, raw in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            raise AttachError(f"line {n}: not JSON") from None
        if not isinstance(row, dict):
            raise AttachError(f"line {n}: not a JSON object")
        for key in REQUIRED:
            if not isinstance(row.get(key), str):
                raise AttachError(f"line {n}: missing {key!r}")
        out.append((n, row))
    if not out:
        raise AttachError("no messages in the thread")
    return out


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
    """Copy `path` into the incident's human folder and return its manifest entry.

    Attaching the same bytes twice is a no-op. A different file with a name already in use gets
    a `-2`, `-3` ... suffix. `recorded_at` defaults to the file's modification time.
    """
    folder = human_dir(incident_id, runs_dir)
    src = Path(path)
    if not src.is_file():
        raise AttachError(f"file not found: {src}")
    kind = check_kind(src)
    data = src.read_bytes()
    parse_thread(data)
    sha = sha256_bytes(data)
    manifest = load_manifest(folder)
    for entry in manifest["files"]:
        if entry["sha256"] == sha:
            return entry
    try:
        when = (
            parse_iso(recorded_at)
            if recorded_at
            else datetime.fromtimestamp(src.stat().st_mtime, UTC)
        )
    except ValueError as exc:
        raise AttachError(str(exc)) from exc
    folder.mkdir(parents=True, exist_ok=True)
    name = _free_name(folder, src.name, {e["name"] for e in manifest["files"]})
    shutil.copyfile(src, folder / name)
    entry = {
        "name": name,
        "kind": kind,
        "sha256": sha,
        "bytes": len(data),
        "added_at": iso_z(datetime.now(UTC)),
        "recorded_at": iso_z(when),
        "author": author,
        "tz": tz,
    }
    updated = {**manifest, "incident_id": incident_id, "files": [*manifest["files"], entry]}
    _write_manifest(folder, updated)
    return entry
