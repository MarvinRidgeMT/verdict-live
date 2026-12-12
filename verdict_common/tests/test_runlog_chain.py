import hashlib
import hmac
import json
import multiprocessing as mp
from pathlib import Path

import pytest

from verdict_common.ids import new_id
from verdict_common.runlog import (
    GENESIS,
    RunlogValidationError,
    append_runlog,
    args_digest,
    chain_key,
    line_hash,
    line_mac,
)
from verdict_common.signing import canonical_json, load_key

WRITERS = 4
LINES_PER_WRITER = 500


def _fields(**overrides: object) -> dict:
    base = {
        "run_id": "run-0123456789ab",
        "incident_id": "inc-0123456789ab",
        "component": "verify",
        "tier": "platform",
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "latency_ms": 1.5,
        "tool": "verify.run",
        "args_digest": args_digest({"x": 1}),
        "ok": True,
        "result_summary": "naïve ✓",
        "evidence_id": new_id("ev"),
    }
    return {**base, **overrides}


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_first_line_is_genesis(tmp_path: Path) -> None:
    line = append_runlog(tmp_path / "runlog.jsonl", **_fields())
    assert line["prev_hash"] == GENESIS == "GENESIS"
    assert _lines(tmp_path / "runlog.jsonl") == [line]


def test_hash_definition(tmp_path: Path) -> None:
    line = append_runlog(tmp_path / "runlog.jsonl", **_fields())
    body = {k: v for k, v in line.items() if k not in ("hash", "mac")}
    expected = hashlib.sha256(GENESIS.encode() + canonical_json(body)).hexdigest()
    assert line["hash"] == expected == line_hash(line)


def test_mac_definition(tmp_path: Path) -> None:
    """mac = HMAC(chain_key, canonical_json(line without mac)), chain_key derived from the
    platform key with its own label, so it is never the document-signing key itself."""
    line = append_runlog(tmp_path / "runlog.jsonl", **_fields())
    key = load_key()
    body = {k: v for k, v in line.items() if k != "mac"}
    expected = hmac.new(chain_key(key), canonical_json(body), hashlib.sha256).hexdigest()
    assert line["mac"] == expected == line_mac(line, key)
    assert chain_key(key) != key


def test_no_key_still_writes_unkeyed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing key must never block a platform writer; the line goes out without `mac`
    and `make audit-verify` fails it as unkeyed."""
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(tmp_path / "missing.key"))
    line = append_runlog(tmp_path / "runlog.jsonl", **_fields())
    assert "mac" not in line and line["hash"] == line_hash(line)


def test_lines_link(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    first = append_runlog(path, **_fields())
    second = append_runlog(path, **_fields(ok=False))
    assert second["prev_hash"] == first["hash"]
    assert [line_hash(x) for x in _lines(path)] == [first["hash"], second["hash"]]


def test_separate_files_are_separate_chains(tmp_path: Path) -> None:
    append_runlog(tmp_path / "a" / "runlog.jsonl", **_fields())
    b = append_runlog(tmp_path / "b" / "runlog.jsonl", **_fields())
    assert b["prev_hash"] == GENESIS


@pytest.mark.parametrize("field", ["hash", "prev_hash", "mac"])
def test_caller_cannot_supply_chain_fields(tmp_path: Path, field: str) -> None:
    with pytest.raises(RunlogValidationError, match=field):
        append_runlog(tmp_path / "runlog.jsonl", **_fields(**{field: "0" * 64}))
    assert not (tmp_path / "runlog.jsonl").exists()


@pytest.mark.parametrize(
    "last",
    [
        '{"legacy": true}\n',
        '{"hash": "nothex"}\n',
        "not json\n",
        '{"hash": "' + "a" * 64 + '", "ok": tr',  # torn write
    ],
)
def test_append_after_damaged_line_keeps_going(tmp_path: Path, last: str) -> None:
    """Never block a platform writer (verify, apply) on a damaged log: chain onto the raw
    bytes of the damaged line and leave it for `make audit-verify` to report."""
    path = tmp_path / "runlog.jsonl"
    path.write_text(last, encoding="utf-8")
    line = append_runlog(path, **_fields())
    raw = last.rstrip("\n").encode("utf-8")
    assert line["prev_hash"] == hashlib.sha256(raw).hexdigest()
    rows = path.read_text(encoding="utf-8").splitlines()
    assert rows[0] == last.rstrip("\n") and json.loads(rows[1]) == line
    assert append_runlog(path, **_fields())["prev_hash"] == line["hash"]


def test_empty_existing_file_starts_genesis(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    path.touch()
    assert append_runlog(path, **_fields())["prev_hash"] == GENESIS


def test_long_last_line_is_found(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    first = append_runlog(path, **_fields(extra={"blob": "x" * 20000}))
    assert append_runlog(path, **_fields())["prev_hash"] == first["hash"]


def _writer(path: str, writer: int, n: int) -> None:
    for i in range(n):
        append_runlog(path, **_fields(extra={"writer": writer, "i": i}))


def test_concurrent_writers_produce_one_valid_chain(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    ctx = mp.get_context("spawn")
    procs = [
        ctx.Process(target=_writer, args=(str(path), w, LINES_PER_WRITER)) for w in range(WRITERS)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=120)
        assert p.exitcode == 0
    lines = _lines(path)
    assert len(lines) == WRITERS * LINES_PER_WRITER
    prev = GENESIS
    for n, line in enumerate(lines, start=1):
        assert line["prev_hash"] == prev, f"line {n}"
        assert line["hash"] == line_hash(line), f"line {n}"
        prev = line["hash"]
    for w in range(WRITERS):
        mine = [x["extra"]["i"] for x in lines if x["extra"]["writer"] == w]
        assert mine == list(range(LINES_PER_WRITER))
