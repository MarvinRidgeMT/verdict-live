import json
import os
import stat
from pathlib import Path

import pytest

from verdict_common import signing
from verdict_common.signing import (
    SigningKeyError,
    canonical_json,
    generate_key,
    key_id,
    load_key,
    load_signed,
    sign,
    verified_pass,
    verify_sig,
    write_signed_json,
)


@pytest.fixture
def key(tmp_path: Path) -> bytes:
    return load_key(generate_key(tmp_path / "k" / "verify.key"))


INC = "inc-0123456789ab"


def _doc() -> dict:
    return {
        "schema_version": "0.1",
        "incident_id": "inc-0123456789ab",
        "contract": "pod_stable_and_slo",
        "pass": True,
        "checks": [{"name": "ready", "pass": True, "observed": 3, "threshold": 3, "detail": ""}],
        "window_s": 120.0,
    }


def test_canonical_json_sorted_compact_utf8() -> None:
    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode()


def test_round_trip(key: bytes) -> None:
    signed = sign(_doc(), key=key)
    assert signed["signature"]["alg"] == "HMAC-SHA256"
    assert signed["signature"]["key_id"] == key_id(key)
    assert verify_sig(signed, key=key)


def test_sign_does_not_mutate_input(key: bytes) -> None:
    doc = _doc()
    sign(doc, key=key)
    assert "signature" not in doc


def test_resign_replaces_signature(key: bytes) -> None:
    twice = sign(sign(_doc(), key=key), key=key)
    assert verify_sig(twice, key=key)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update({"pass": False}),
        lambda d: d.update({"contract": "other"}),
        lambda d: d.update({"extra": 1}),
        lambda d: d.pop("window_s"),
        lambda d: d["checks"][0].update({"observed": 2}),
        lambda d: d.update({"window_s": 120.0000001}),
    ],
)
def test_any_field_change_breaks_signature(key: bytes, mutate) -> None:
    signed = sign(_doc(), key=key)
    tampered = json.loads(json.dumps(signed))
    mutate(tampered)
    assert not verify_sig(tampered, key=key)


def test_flip_pass_breaks_signature(key: bytes) -> None:
    signed = sign({**_doc(), "pass": False}, key=key)
    assert not verify_sig({**signed, "pass": True}, key=key)


def test_unsigned_rejected(key: bytes) -> None:
    assert not verify_sig(_doc(), key=key)
    assert not verified_pass(_doc(), incident_id=INC, key=key)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "x",
        {},
        {"alg": "HMAC-SHA1", "key_id": "", "value": ""},
        {"alg": "HMAC-SHA256", "key_id": "0" * 16, "value": "00"},
        {"alg": "HMAC-SHA256", "value": "00"},
        {"alg": "HMAC-SHA256", "key_id": None, "value": 5},
    ],
)
def test_malformed_signature_rejected(key: bytes, bad) -> None:
    assert not verify_sig({**_doc(), "signature": bad}, key=key)


def test_wrong_key_rejected(key: bytes, tmp_path: Path) -> None:
    other = load_key(generate_key(tmp_path / "other.key"))
    forged = sign(_doc(), key=other)
    assert not verify_sig(forged, key=key)


def test_wrong_key_id_with_valid_value_rejected(key: bytes) -> None:
    signed = sign(_doc(), key=key)
    signed["signature"] = {**signed["signature"], "key_id": "f" * 16}
    assert not verify_sig(signed, key=key)


def test_signature_transplant_rejected(key: bytes) -> None:
    good = sign({**_doc(), "incident_id": "inc-aaaaaaaaaaaa"}, key=key)
    forged = {**_doc(), "incident_id": "inc-bbbbbbbbbbbb", "signature": good["signature"]}
    assert not verify_sig(forged, key=key)


@pytest.mark.parametrize("not_a_doc", [None, [], "doc", 3])
def test_non_dict_rejected(key: bytes, not_a_doc) -> None:
    assert not verify_sig(not_a_doc, key=key)


def _signed_verify(key: bytes, **overrides: object) -> dict:
    return sign({**_doc(), **overrides}, key=key, doc_type="verify")


def test_verified_pass(key: bytes) -> None:
    assert verified_pass(_signed_verify(key), incident_id=INC, key=key)
    assert _signed_verify(key)["doc_type"] == "verify"
    assert not verified_pass(_signed_verify(key, **{"pass": False}), incident_id=INC, key=key)
    assert not verified_pass(_signed_verify(key, **{"pass": "true"}), incident_id=INC, key=key)


def test_verified_pass_checks_incident(key: bytes) -> None:
    assert not verified_pass(_signed_verify(key), incident_id="inc-ffffffffffff", key=key)


def test_verified_pass_requires_the_incident() -> None:
    with pytest.raises(TypeError):
        verified_pass(_doc())  # type: ignore[call-arg]


@pytest.mark.parametrize("doc_type", [None, "fixtest", "apply"])
def test_verified_pass_requires_a_verify_document(key: bytes, doc_type: str | None) -> None:
    """A signed fixtest.json (also `pass: true`, same incident) renamed to verify.json
    must not count as a verify result."""
    other = sign(_doc(), key=key, doc_type=doc_type)
    assert verify_sig(other, key=key)
    assert not verified_pass(other, incident_id=INC, key=key)


def test_doc_type_is_covered_by_the_signature(key: bytes) -> None:
    fixtest = sign(_doc(), key=key, doc_type="fixtest")
    assert not verify_sig({**fixtest, "doc_type": "verify"}, key=key)


def test_key_id_reveals_no_hash_of_the_key(key: bytes) -> None:
    import hashlib

    assert key_id(key) not in hashlib.sha256(key).hexdigest()
    assert key_id(key) not in key.hex()
    assert len(key_id(key)) == 16


def test_roundtrip_through_file_unicode_float(key: bytes, tmp_path: Path) -> None:
    doc = {**_doc(), "detail": "naïve ✓ 日本", "p95_ms": 0.1 + 0.2, "big": 1e300, "neg": -0.0}
    path = tmp_path / "runs" / "inc" / "verify.json"
    written = write_signed_json(path, doc, key=key)
    assert verify_sig(written, key=key)
    assert load_signed(path, key=key) == written


def test_write_signed_json_is_atomic_and_indented(key: bytes, tmp_path: Path) -> None:
    path = tmp_path / "out" / "verify.json"
    write_signed_json(path, _doc(), key=key)
    assert path.read_text(encoding="utf-8").startswith("{\n  ")
    assert [p.name for p in path.parent.iterdir()] == ["verify.json"]


def test_load_signed_rejects_tampered_and_unreadable(key: bytes, tmp_path: Path) -> None:
    path = tmp_path / "verify.json"
    write_signed_json(path, _doc(), key=key)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["pass"] = False
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert load_signed(path, key=key) is None
    path.write_text("{not json", encoding="utf-8")
    assert load_signed(path, key=key) is None
    assert load_signed(tmp_path / "missing.json", key=key) is None


def test_keygen_idempotent_and_private(tmp_path: Path) -> None:
    path = tmp_path / "secrets" / "verify.key"
    generate_key(path)
    first = path.read_bytes()
    generate_key(path)
    assert path.read_bytes() == first
    assert len(first) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_missing_key_raises(tmp_path: Path) -> None:
    with pytest.raises(SigningKeyError, match="make keys"):
        load_key(tmp_path / "nope.key")


def test_wrong_length_rejected(tmp_path: Path) -> None:
    path = tmp_path / "verify.key"
    path.write_bytes(b"short")
    path.chmod(0o600)
    with pytest.raises(SigningKeyError, match="32 bytes"):
        load_key(path)


def test_symlinked_key_rejected(tmp_path: Path) -> None:
    real = generate_key(tmp_path / "real.key")
    link = tmp_path / "link.key"
    link.symlink_to(real)
    with pytest.raises(SigningKeyError, match="symlink"):
        load_key(link)


def test_keygen_leaves_an_existing_directory_alone(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    generate_key(shared / "verify.key")
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755


def test_write_failure_leaves_no_temp_file(key: bytes, tmp_path: Path) -> None:
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        write_signed_json(out / "verify.json", {**_doc(), "bad": float("nan")}, key=key)
    assert not out.exists() or list(out.iterdir()) == []


def test_key_must_be_a_regular_file(tmp_path: Path) -> None:
    folder = tmp_path / "verify.key"
    folder.mkdir(mode=0o700)
    with pytest.raises(SigningKeyError, match="regular file"):
        load_key(folder)


def test_keygen_failure_leaves_no_partial_key(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "verify.key"

    def boom(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError, match="disk full"):
        generate_key(path)
    assert not path.exists()


def test_key_loaded_once_survives_removal(tmp_path: Path) -> None:
    """A process keeps the key it first loaded, so a key removed or rotated during a long
    verify window can't strand an applied fix without a signed receipt."""
    path = generate_key(tmp_path / "verify.key")
    first = load_key(path)
    path.unlink()
    assert load_key(path) == first


def test_cli_keygen_reports_os_errors(tmp_path: Path, monkeypatch, capsys) -> None:
    def boom(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", boom)
    assert signing.main(["keygen", "--path", str(tmp_path / "k.key")]) == 1
    assert "No space left on device" in capsys.readouterr().err


def test_loose_mode_rejected(tmp_path: Path) -> None:
    path = generate_key(tmp_path / "verify.key")
    path.chmod(0o644)
    with pytest.raises(SigningKeyError, match="600"):
        load_key(path)


def test_key_path_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(tmp_path / "a.key"))
    assert signing.key_path() == tmp_path / "a.key"
    monkeypatch.delenv("VERDICT_VERIFY_KEY")
    monkeypatch.setenv("VERDICT_SECRETS_DIR", str(tmp_path))
    assert signing.key_path() == tmp_path / "verify.key"


def test_default_key_comes_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = generate_key(tmp_path / "env.key")
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(path))
    assert verify_sig(sign(_doc()), key=load_key(path))


def test_tests_never_use_the_real_key() -> None:
    real = Path(__file__).resolve().parents[2] / ".secrets" / "verify.key"
    assert signing.key_path() != real
    assert os.environ.get("VERDICT_VERIFY_KEY")


def test_cli_keygen(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "cli.key"
    assert signing.main(["keygen", "--path", str(path)]) == 0
    assert path.stat().st_size == 32
    assert str(path) in capsys.readouterr().out
