"""attach(): copy a chat thread into runs/<incident_id>/human/ with a SHA-256 manifest.

Ported from abhinav/messy-input 4126060; text threads only (no voice notes, no screenshots).
"""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from evidence.human import __main__ as cli
from evidence.human.attach import AttachError, attach, load_manifest

INC = "inc-0123456789ab"
ROW = {"ts": "2026-12-03T14:02:10Z", "author": "oncall", "channel": "#incident", "text": "hi"}
THREAD = (json.dumps(ROW) + "\n").encode()


def _file(tmp_path: Path, name: str, data: bytes = THREAD) -> Path:
    path = tmp_path / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_attach_records_sha256_and_kind(tmp_path):
    runs = tmp_path / "runs"
    entry = attach(INC, _file(tmp_path, "thread.jsonl"), runs_dir=runs, author="sid", tz="UTC")
    assert entry["kind"] == "thread"
    assert entry["sha256"] == hashlib.sha256(THREAD).hexdigest()
    assert entry["bytes"] == len(THREAD) and entry["author"] == "sid" and entry["tz"] == "UTC"
    assert (runs / INC / "human" / "thread.jsonl").read_bytes() == THREAD
    manifest = load_manifest(runs / INC / "human")
    assert manifest["incident_id"] == INC and manifest["schema_version"] == "0.1"
    assert manifest["files"] == [entry]


def test_attach_same_file_twice_is_noop(tmp_path):
    runs = tmp_path / "runs"
    src = _file(tmp_path, "thread.jsonl")
    assert attach(INC, src, runs_dir=runs) == attach(INC, src, runs_dir=runs)
    assert len(load_manifest(runs / INC / "human")["files"]) == 1


def test_attach_name_collision_gets_suffix(tmp_path):
    runs = tmp_path / "runs"
    attach(INC, _file(tmp_path, "thread.jsonl"), runs_dir=runs)
    other = tmp_path / "other" / "thread.jsonl"
    other.parent.mkdir()
    other.write_bytes(THREAD + THREAD)
    assert attach(INC, other, runs_dir=runs)["name"] == "thread-2.jsonl"
    names = [f["name"] for f in load_manifest(runs / INC / "human")["files"]]
    assert names == ["thread.jsonl", "thread-2.jsonl"]


@pytest.mark.parametrize("name", ["note.m4a", "shot.png", "voice.wav", "notes.docx", "t.txt"])
def test_attach_refuses_anything_but_a_text_thread(tmp_path, name):
    with pytest.raises(AttachError, match=r"only chat threads \(\.jsonl"):
        attach(INC, _file(tmp_path, name, b"x"), runs_dir=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"not json\n", "line 1: not JSON"),
        (b'["a"]\n', "line 1: not a JSON object"),
        (b'{"ts": "2026-12-03T14:02:10Z"}\n', "line 1: missing 'text'"),
        (b'{"text": "hi"}\n', "line 1: missing 'ts'"),
        (b"", "no messages"),
    ],
)
def test_attach_refuses_a_malformed_thread(tmp_path, data, why):
    with pytest.raises(AttachError, match=why):
        attach(INC, _file(tmp_path, "thread.jsonl", data), runs_dir=tmp_path / "runs")


@pytest.mark.parametrize("bad", ["inc-123", "../etc", "inc-0123456789AB", "run-0123456789ab"])
def test_attach_rejects_bad_incident_id(tmp_path, bad):
    with pytest.raises(AttachError, match="incident id"):
        attach(bad, _file(tmp_path, "thread.jsonl"), runs_dir=tmp_path / "runs")


def test_attach_rejects_missing_file(tmp_path):
    with pytest.raises(AttachError, match="not found"):
        attach(INC, tmp_path / "nope.jsonl", runs_dir=tmp_path / "runs")


def test_recorded_at_defaults_to_file_mtime_utc(tmp_path):
    src = _file(tmp_path, "thread.jsonl")
    stamp = datetime(2026, 12, 1, 14, 5, 6, tzinfo=UTC).timestamp()
    os.utime(src, (stamp, stamp))
    assert attach(INC, src, runs_dir=tmp_path / "runs")["recorded_at"] == "2026-12-01T14:05:06Z"


def test_recorded_at_explicit_is_normalized_to_utc(tmp_path):
    src = _file(tmp_path, "thread.jsonl")
    entry = attach(INC, src, runs_dir=tmp_path / "runs", recorded_at="2026-12-01T19:35:00+05:30")
    assert entry["recorded_at"] == "2026-12-01T14:05:00Z"


def test_cli_attach_prints_hash_and_refuses_audio(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "runs"))
    assert cli.main(["attach", INC, str(_file(tmp_path, "thread.jsonl"))]) == 0
    assert "thread.jsonl  thread  sha256=" in capsys.readouterr().out
    assert cli.main(["attach", INC, str(_file(tmp_path, "note.m4a", b"x"))]) == 2
    assert "only chat threads" in capsys.readouterr().err
