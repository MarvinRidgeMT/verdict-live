"""Sign and check platform documents (verify.json, undo.json, apply.json, fixtest.json).

    from verdict_common.signing import write_signed_json, verified_pass, load_signed

    write_signed_json(run_dir / "verify.json", doc)        # verify/ (platform) only
    doc = load_signed(run_dir / "verify.json")              # None if unsigned or forged
    if doc is not None and verified_pass(doc): ...          # scorer, approval page

The signature is HMAC-SHA256 over the canonical JSON (sorted keys, no whitespace,
UTF-8) of the document without its `signature` field, stored as
`signature: {alg: "HMAC-SHA256", key_id, value}`. The key is 32 random bytes in
`.secrets/verify.key` (mode 600, created by `make keys`). Only platform code (verify,
scorer, approval-page backend) reads it. See docs/platform/audit-chain.md for the threat
model.

Key location: $VERDICT_VERIFY_KEY, else $VERDICT_SECRETS_DIR/verify.key, else
<repo>/.secrets/verify.key. Tests point VERDICT_VERIFY_KEY at a throwaway key.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ALG = "HMAC-SHA256"
KEY_BYTES = 32
KEY_ID_HEX_CHARS = 16
SIGNATURE_FIELD = "signature"
KEY_ID_LABEL = b"verdict-live/verify-key-id/v1"
REPO_ROOT = Path(__file__).resolve().parents[1]


class SigningKeyError(RuntimeError):
    """The signing key is missing, the wrong size, or readable by other users."""


def canonical_json(obj: Any) -> bytes:
    """Sorted keys, no whitespace, UTF-8, no NaN/Infinity (they are not JSON).

    Python's own float repr (shortest round-trip) makes this stable across a
    json.dumps -> json.loads -> canonical_json cycle. It is not RFC 8785 (JCS), so
    other languages must call this function (or port it exactly), not re-implement it.
    """
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def key_path() -> Path:
    explicit = os.environ.get("VERDICT_VERIFY_KEY")
    if explicit:
        return Path(explicit)
    secrets_dir = os.environ.get("VERDICT_SECRETS_DIR")
    return (Path(secrets_dir) if secrets_dir else REPO_ROOT / ".secrets") / "verify.key"


def generate_key(path: Path | None = None) -> Path:
    """Create a 32-byte key with mode 600 (directory 700). Never overwrites an existing key."""
    target = Path(path) if path is not None else key_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target.parent.chmod(0o700)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        load_key(target)  # an existing key must still be valid
        return target
    try:
        os.write(fd, secrets.token_bytes(KEY_BYTES))
        os.fchmod(fd, 0o600)  # umask can't loosen it, but be explicit
    finally:
        os.close(fd)
    return target


def load_key(path: Path | None = None) -> bytes:
    target = Path(path) if path is not None else key_path()
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
        key = target.read_bytes()
    except FileNotFoundError as exc:
        raise SigningKeyError(f"no signing key at {target}; run `make keys`") from exc
    if mode & 0o077:
        raise SigningKeyError(f"{target} has mode {mode:o}; it must be 600 (chmod 600 it)")
    if len(key) != KEY_BYTES:
        raise SigningKeyError(f"{target} must hold exactly {KEY_BYTES} bytes, has {len(key)}")
    return key


def key_id(key: bytes) -> str:
    """Names the key without revealing anything about it: an HMAC of a fixed label, i.e.
    one more MAC output of the kind every signed document already carries (never a hash
    or slice of the key itself)."""
    return hmac.new(key, KEY_ID_LABEL, hashlib.sha256).hexdigest()[:KEY_ID_HEX_CHARS]


def _unsigned(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k != SIGNATURE_FIELD}


def _mac(key: bytes, doc: dict[str, Any]) -> str:
    return hmac.new(key, canonical_json(_unsigned(doc)), hashlib.sha256).hexdigest()


def sign(doc: dict[str, Any], key: bytes | None = None) -> dict[str, Any]:
    """A copy of `doc` with a fresh signature (any old one is replaced)."""
    key = key if key is not None else load_key()
    body = _unsigned(doc)
    return {**body, SIGNATURE_FIELD: {"alg": ALG, "key_id": key_id(key), "value": _mac(key, body)}}


def verify_sig(doc: Any, key: bytes | None = None) -> bool:
    """True only for a dict whose signature was made with our key over exactly this content.

    Unsigned, malformed or forged documents give False. A missing or unsafe key raises
    SigningKeyError: a broken setup must not quietly mark every result unverified.
    """
    key = key if key is not None else load_key()
    if not isinstance(doc, dict):
        return False
    sig = doc.get(SIGNATURE_FIELD)
    if not isinstance(sig, dict) or sig.get("alg") != ALG:
        return False
    value, kid = sig.get("value"), sig.get("key_id")
    if not isinstance(value, str) or not isinstance(kid, str):
        return False
    if not hmac.compare_digest(kid, key_id(key)):
        return False
    try:
        expected = _mac(key, doc)
    except (TypeError, ValueError):  # not JSON-serialisable, NaN
        return False
    # Constant-time compare: https://docs.python.org/3/library/hmac.html#hmac.compare_digest
    return hmac.compare_digest(value, expected)


def verified_pass(doc: Any, incident_id: str | None = None, key: bytes | None = None) -> bool:
    """The scorer/approval-page helper: signed by the platform AND `pass` is exactly True
    AND (when given) it is about `incident_id`. Pass the incident you are deciding on, so a
    validly signed result copied from another incident can't be replayed."""
    if not verify_sig(doc, key=key) or doc.get("pass") is not True:
        return False
    return incident_id is None or doc.get("incident_id") == incident_id


def load_signed(path: str | Path, key: bytes | None = None) -> dict[str, Any] | None:
    """The document at `path` if its signature is valid; None if missing, unreadable,
    unsigned or forged."""
    key = key if key is not None else load_key()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if verify_sig(doc, key=key) else None


def write_signed_json(
    path: str | Path, doc: dict[str, Any], key: bytes | None = None
) -> dict[str, Any]:
    """Sign `doc` and write it atomically (tmp file + rename). Returns the signed document."""
    signed = sign(doc, key=key)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(signed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return signed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m verdict_common.signing")
    sub = parser.add_subparsers(dest="cmd", required=True)
    keygen = sub.add_parser("keygen", help="create the signing key if it does not exist")
    keygen.add_argument("--path", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        path = generate_key(args.path)
    except SigningKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"signing key ready: {path} (mode 600, key_id {key_id(load_key(path))})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
