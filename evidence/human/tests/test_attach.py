"""attach(): copy human files into runs/<incident_id>/human/ and record them in manifest.json."""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from evidence.human.attach import AttachError, attach, load_manifest

INC = "inc-0123456789ab"


def _file(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_attach_records_sha256_and_kind(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    src = _file(tmp_path, "note.m4a", b"audio-bytes")
    entry = attach(INC, src, runs_dir=runs, author="sid", tz="Asia/Kolkata")
    assert entry["kind"] == "audio"
    assert entry["sha256"] == hashlib.sha256(b"audio-bytes").hexdigest()
    assert entry["bytes"] == len(b"audio-bytes")
    assert entry["author"] == "sid" and entry["tz"] == "Asia/Kolkata"
    assert (runs / INC / "human" / "note.m4a").read_bytes() == b"audio-bytes"
    manifest = load_manifest(runs / INC / "human")
    assert manifest["incident_id"] == INC
    assert manifest["schema_version"] == "0.1"
    assert manifest["files"] == [entry]


def test_attach_same_file_twice_is_noop(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    src = _file(tmp_path, "thread.jsonl", b'{"ts":"2026-12-01T14:00:00Z"}\n')
    first = attach(INC, src, runs_dir=runs)
    second = attach(INC, src, runs_dir=runs)
    assert first == second
    assert len(load_manifest(runs / INC / "human")["files"]) == 1


def test_attach_name_collision_gets_suffix(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    attach(INC, _file(tmp_path, "shot.png", b"one"), runs_dir=runs)
    other = tmp_path / "other" / "shot.png"
    other.parent.mkdir()
    other.write_bytes(b"two")
    entry = attach(INC, other, runs_dir=runs)
    assert entry["name"] == "shot-2.png"
    names = [f["name"] for f in load_manifest(runs / INC / "human")["files"]]
    assert names == ["shot.png", "shot-2.png"]
    assert (runs / INC / "human" / "shot-2.png").read_bytes() == b"two"


def test_attach_rejects_unknown_extension(tmp_path: Path) -> None:
    with pytest.raises(AttachError, match="extension"):
        attach(INC, _file(tmp_path, "notes.docx", b"x"), runs_dir=tmp_path / "runs")


@pytest.mark.parametrize("bad", ["inc-123", "../etc", "inc-0123456789AB", "run-0123456789ab"])
def test_attach_rejects_bad_incident_id(tmp_path: Path, bad: str) -> None:
    with pytest.raises(AttachError, match="incident id"):
        attach(bad, _file(tmp_path, "a.png", b"x"), runs_dir=tmp_path / "runs")


def test_attach_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(AttachError, match="not found"):
        attach(INC, tmp_path / "nope.png", runs_dir=tmp_path / "runs")


def test_recorded_at_defaults_to_file_mtime_utc(tmp_path: Path) -> None:
    src = _file(tmp_path, "a.png", b"x")
    stamp = datetime(2026, 12, 1, 14, 5, 6, tzinfo=UTC).timestamp()
    os.utime(src, (stamp, stamp))
    entry = attach(INC, src, runs_dir=tmp_path / "runs")
    assert entry["recorded_at"] == "2026-12-01T14:05:06Z"


def test_recorded_at_explicit_is_normalized_to_utc(tmp_path: Path) -> None:
    src = _file(tmp_path, "a.png", b"x")
    entry = attach(INC, src, runs_dir=tmp_path / "runs", recorded_at="2026-12-01T19:35:00+05:30")
    assert entry["recorded_at"] == "2026-12-01T14:05:00Z"


def test_manifest_is_valid_json_after_attach(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    attach(INC, _file(tmp_path, "a.png", b"x"), runs_dir=runs)
    json.loads((runs / INC / "human" / "manifest.json").read_text())
