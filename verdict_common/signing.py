"""Sign and check platform documents (verify.json, undo.json, apply.json, fixtest.json).

    from verdict_common.signing import write_signed_json, verified_pass, load_signed

    write_signed_json(run_dir / "verify.json", doc, "verify")   # verify/ (platform) only
    doc = load_signed(run_dir / "verify.json")                   # None if unsigned or forged
    if doc is not None and verified_pass(doc, incident_id=inc, run_id=run, fix_commit=sha): ...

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
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ALG = "HMAC-SHA256"
KEY_BYTES = 32
KEY_ID_HEX_CHARS = 16
SIGNATURE_FIELD = "signature"
DOC_TYPE_FIELD = "doc_type"
VERIFY_DOC_TYPE = "verify"
KEY_ID_LABEL = b"verdict-live/verify-key-id/v1"
REPO_ROOT = Path(__file__).resolve().parents[1]
_KEY_CACHE: dict[str, bytes] = {}  # absolute key path -> key; see load_key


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
    """Create a 32-byte key with mode 600. Never overwrites an existing key. A directory it
    has to create gets mode 700; an existing directory's mode is left alone.

    The key is fully written and fsynced to a temp file first, then hard-linked into place
    (link fails if the name exists), so a crash or a full disk never leaves a partial key.
    """
    target = Path(path) if path is not None else key_path()
    if not target.parent.exists():
        target.parent.mkdir(parents=True, mode=0o700)
        target.parent.chmod(0o700)  # mkdir's mode is filtered by the umask
    if target.exists() or target.is_symlink():
        _read_key(target)  # an existing key must still be valid
        return target
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        _write_all(fd, secrets.token_bytes(KEY_BYTES))
        os.fsync(fd)
        os.close(fd)
        fd = -1
        try:
            os.link(tmp, target)  # atomic, never overwrites
        except FileExistsError:
            _read_key(target)  # another process won the race; its key must be valid
    finally:
        if fd >= 0:
            os.close(fd)
        Path(tmp).unlink(missing_ok=True)
    return target


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def load_key(path: Path | None = None) -> bytes:
    """The key at `path` (default `key_path()`). The first successful load is kept for the
    life of the process, so a key removed or rotated mid-run (say, during a long verify
    window) can't strand an applied fix without a signed receipt. Restart platform
    processes after rotating the key."""
    target = Path(path) if path is not None else key_path()
    cache_key = os.path.abspath(target)
    if cache_key not in _KEY_CACHE:
        _KEY_CACHE[cache_key] = _read_key(target)
    return _KEY_CACHE[cache_key]


def _read_key(target: Path) -> bytes:
    """Read the key through one file descriptor (no check-then-use race): refuse a
    symlink, anything but a regular file, a file another user owns, and any mode wider
    than 600."""
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise SigningKeyError(f"no signing key at {target}; run `make keys`") from exc
    except OSError as exc:
        if target.is_symlink():
            raise SigningKeyError(f"{target} is a symlink; the key must be a regular file") from exc
        raise SigningKeyError(f"can't open the signing key {target}: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SigningKeyError(f"{target} must be a regular file")
        if info.st_uid != os.getuid():
            raise SigningKeyError(f"{target} is owned by another user")
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o077:
            raise SigningKeyError(f"{target} has mode {mode:o}; it must be 600 (chmod 600 it)")
        key = os.read(fd, KEY_BYTES + 1)
    finally:
        os.close(fd)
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


def sign(
    doc: dict[str, Any], key: bytes | None = None, doc_type: str | None = None
) -> dict[str, Any]:
    """A copy of `doc` with a fresh signature (any old one is replaced). `doc_type` (e.g.
    "verify", "undo", "apply", "fixtest") is stored in the signed body, so one kind of
    signed document can't be passed off as another."""
    key = key if key is not None else load_key()
    body = _unsigned(doc) if doc_type is None else {**_unsigned(doc), DOC_TYPE_FIELD: doc_type}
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


_UNCHECKED: Any = object()  # verified_pass: the caller didn't ask for this binding


def verified_pass(
    doc: Any,
    *,
    incident_id: str,
    run_id: str | None = _UNCHECKED,
    fix_commit: str | None = _UNCHECKED,
    key: bytes | None = None,
) -> bool:
    """The scorer/approval-page helper. True only if the platform signed it, it is a verify
    result (`doc_type` "verify"), `pass` is exactly True, and it is about `incident_id`, the
    incident you are deciding on (so a signed result from another incident, or a signed
    fixtest.json renamed to verify.json, is refused).

    Pass `run_id` and `fix_commit` (the manifests SHA you expect was verified) whenever you
    know them: the document must then name exactly that run and commit, so a genuine pass
    from an earlier run or attempt of the same incident can't be replayed (red team EF-05).
    A document without the field, or a None/empty value on either side, is refused.
    """
    if not (
        verify_sig(doc, key=key)
        and doc.get(DOC_TYPE_FIELD) == VERIFY_DOC_TYPE
        and doc.get("pass") is True
        and doc.get("incident_id") == incident_id
    ):
        return False
    for field, expected in (("run_id", run_id), ("fix_commit", fix_commit)):
        if expected is _UNCHECKED:
            continue
        actual = doc.get(field)
        if not isinstance(expected, str) or not expected or actual != expected:
            return False
    return True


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
    path: str | Path,
    doc: dict[str, Any],
    doc_type: str | None = None,
    key: bytes | None = None,
) -> dict[str, Any]:
    """Sign `doc` (see `sign`) and write it atomically. Returns the signed document."""
    signed = sign(doc, key=key, doc_type=doc_type)
    write_json_atomic(path, signed)
    return signed


def write_json_atomic(path: str | Path, doc: dict[str, Any]) -> None:
    """Write strict JSON to a unique temp file in the same folder, fsync, rename over
    `path`. On any error the temp file is removed and `path` is untouched."""
    target = Path(path)
    text = json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m verdict_common.signing")
    sub = parser.add_subparsers(dest="cmd", required=True)
    keygen = sub.add_parser("keygen", help="create the signing key if it does not exist")
    keygen.add_argument("--path", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        path = generate_key(args.path)
        kid = key_id(_read_key(path))
    except SigningKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:  # disk full, permissions: generate_key already cleaned up
        print(f"error: could not create the signing key: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(f"signing key ready: {path} (mode 600, key_id {kid})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
