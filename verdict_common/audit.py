"""Check that run logs weren't edited and that verify documents were signed by the platform.

    make audit-verify [RUN=<run folder>]     # python -m verdict_common.audit verify [--run R]
    make audit-seal LOG=runs/<run>/runlog.jsonl

What `verify` checks under runs/ (or $VERDICT_RUNS_DIR):
- every `*.jsonl` run log: each line's `hash` recomputes, line 1 has `prev_hash` GENESIS
  and every later `prev_hash` equals the line before it's `hash`;
- every run-log line's `mac` (HMAC under a key derived from the platform key, see
  verdict_common.runlog) recomputes. This is what catches a log rewritten and fully
  re-hashed *before* it was sealed (red team EF-06). A line without `mac` fails; with
  `--allow-unkeyed` (ALLOW_UNKEYED=1), a log with no `mac` on any line (written before the
  chain was keyed) passes with an "unkeyed (legacy)" note instead, since a rewrite of it
  before its seal can't be detected;
- the seal in runs/chain_index.jsonl (latest entry per log): the log still has at least the
  sealed number of lines and the sealed line's hash is the sealed final hash. This is what
  catches a cut-off tail, a whole log deleted, or a log rewritten and fully re-hashed;
- runs/chain_index.jsonl itself: a chain, and every entry signed with the platform key;
- every verify.json, undo.json, apply.json, resync.json and fixtest.json: a valid platform
  signature.

It prints `OK: ...` (exit 0), or one `FAIL <path>:<line>: <reason>` per bad file (the first
bad line in it) and exits 1. A missing or unsafe key exits 2. See docs/platform/audit-chain.md.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from verdict_common.runlog import (
    GENESIS,
    MAC_FIELD,
    chained_append,
    is_hex_hash,
    line_hash,
    mac_matches,
    utc_now_iso,
)
from verdict_common.signing import (
    DOC_TYPE_FIELD,
    SIGNATURE_FIELD,
    SigningKeyError,
    canonical_json,
    load_key,
    sign,
    verify_sig,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_NAME = "chain_index.jsonl"
SEAL_KIND = "chain_seal"
SIGNED_DOCUMENTS = frozenset(
    {"verify.json", "undo.json", "apply.json", "resync.json", "fixtest.json"}
)
RUN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int | None
    reason: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line is not None else self.path
        return f"{where}: {self.reason}"


@dataclass(frozen=True)
class AuditReport:
    ok: bool
    checked_logs: int
    checked_docs: int
    findings: tuple[Finding, ...] = ()
    notes: tuple[str, ...] = field(default=())
    index_head: str | None = None  # publish this outside the machine; check it later


@dataclass(frozen=True)
class _Scan:
    hashes: tuple[str, ...]
    finding: Finding | None
    lines: tuple[dict[str, Any], ...] = ()
    unkeyed: bool = False  # a legacy log with no `mac` on any line (only with allow_unkeyed)


def runs_dir() -> Path:
    explicit = os.environ.get("VERDICT_RUNS_DIR")
    return Path(explicit) if explicit else REPO_ROOT / "runs"


def _display(path: Path, base: Path | None = None) -> str:
    base = base if base is not None else runs_dir().parent
    try:
        return str(path.resolve().relative_to(base.resolve()))
    except ValueError:
        return str(path)


# --- one chained file --------------------------------------------------------------------


def _scan_chain(
    path: Path,
    hash_of: Callable[[dict[str, Any]], str] = line_hash,
    base: Path | None = None,
    mac_key: bytes | None = None,
    allow_unkeyed: bool = False,
) -> _Scan:
    """Walk the chain; stop at the first bad line. Returns every good line's hash.

    With `mac_key` (run logs; the seal index is signed instead), every line's `mac` must
    recompute. With `allow_unkeyed` too, a log whose *first* line has no `mac` is read as a
    legacy unkeyed log: then no line may have one, and the scan is marked `unkeyed`."""
    shown = _display(path, base)
    try:
        with path.open("rb") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)  # never read a line a writer is halfway through
            raw = fh.read()
    except OSError as exc:  # vanished or unreadable since it was listed: a finding, not a crash
        return _Scan((), Finding(shown, None, f"unreadable ({exc.strerror or exc})"))
    rows = raw.split(b"\n")
    if rows and rows[-1] == b"":
        rows.pop()
    elif rows:
        return _Scan((), Finding(shown, len(rows), "no trailing newline (torn or edited)"))
    hashes: list[str] = []
    lines: list[dict[str, Any]] = []
    prev = GENESIS
    keyed: bool | None = None if mac_key is not None else False
    for n, row in enumerate(rows, start=1):
        reason = _check_line(row, n, prev, hash_of)
        if not reason and mac_key is not None:
            line = json.loads(row)
            if keyed is None:
                keyed = MAC_FIELD in line or not allow_unkeyed
            reason = _check_mac(line, mac_key, keyed)
        if reason:
            return _Scan(tuple(hashes), Finding(shown, n, reason), tuple(lines))
        lines.append(json.loads(row))
        prev = lines[-1]["hash"]
        hashes.append(prev)
    return _Scan(tuple(hashes), None, tuple(lines), unkeyed=keyed is False and mac_key is not None)


def _check_mac(line: dict[str, Any], key: bytes, keyed: bool) -> str | None:
    if not keyed:
        if MAC_FIELD in line:
            return "has a `mac` but the log's first line has none (mixed keyed and unkeyed)"
        return None
    if MAC_FIELD not in line:
        return "unkeyed line: no `mac` (not written by append_runlog with the platform key)"
    if not is_hex_hash(line[MAC_FIELD]):
        return "malformed `mac`"
    try:
        ok = mac_matches(line, key)
    except (TypeError, ValueError):
        return "line can't be canonicalised"
    if not ok:
        return "`mac` does not match (line rewritten or re-chained without the platform key)"
    return None


def _check_line(
    row: bytes, n: int, prev: str, hash_of: Callable[[dict[str, Any]], str]
) -> str | None:
    if not row.strip():
        return "empty line"
    try:
        line = json.loads(row)
    except ValueError:
        return "not valid JSON"
    if not isinstance(line, dict):
        return "not a JSON object"
    if not is_hex_hash(line.get("hash")):
        return "missing or malformed `hash` (unchained line)"
    if line.get("prev_hash") != prev:
        if n == 1:
            return f"prev_hash should be {GENESIS} on the first line (first line removed?)"
        return f"prev_hash does not match line {n - 1}'s hash (line deleted, inserted or reordered)"
    try:
        expected = hash_of(line)
    except (TypeError, ValueError):
        return "line can't be canonicalised"
    if line["hash"] != expected:
        return "hash does not match the line's content (line edited)"
    return None


def verify_chain(
    path: str | Path, key: bytes | None = None, allow_unkeyed: bool = False
) -> Finding | None:
    """The first bad line of one chained run log (1-based), or None. Checks the hash chain
    and every line's `mac` under the platform key (`load_key()` unless `key` is given), so a
    log rewritten and re-chained without the key fails. A missing key raises
    SigningKeyError. `allow_unkeyed`: accept a legacy log with no `mac` on any line."""
    key = key if key is not None else load_key()
    return _scan_chain(Path(path), mac_key=key, allow_unkeyed=allow_unkeyed).finding


# --- documents ---------------------------------------------------------------------------


def verify_document(
    path: str | Path, key: bytes | None = None, base: Path | None = None
) -> Finding | None:
    target = Path(path)
    shown = _display(target, base)
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        return Finding(shown, None, f"unreadable ({exc.strerror or exc})")
    except ValueError:
        return Finding(shown, None, "not valid JSON")
    if not isinstance(doc, dict) or SIGNATURE_FIELD not in doc:
        return Finding(shown, None, "unsigned (not written by the platform): not verified")
    if not verify_sig(doc, key=key):
        return Finding(shown, None, "bad signature (edited, forged or another key)")
    expected = target.name.removesuffix(".json")
    if doc.get(DOC_TYPE_FIELD) != expected:
        why = f"doc_type is {doc.get(DOC_TYPE_FIELD)!r}, expected {expected!r}"
        return Finding(shown, None, f"{why} (another signed document under this name)")
    return None


# --- seal index --------------------------------------------------------------------------


def _index_hash(entry: dict[str, Any]) -> str:
    """Index lines are chained over everything except `hash` and `signature`; the
    signature then covers the line including its chain fields."""
    body = {k: v for k, v in entry.items() if k not in ("hash", SIGNATURE_FIELD)}
    prev = str(entry.get("prev_hash", ""))
    return hashlib.sha256(prev.encode("utf-8") + canonical_json(body)).hexdigest()


def seal_runlog(
    path: str | Path, runs: Path | None = None, key: bytes | None = None
) -> dict[str, Any]:
    """Record a run log's line count and final hash as a signed, chained entry in
    runs/chain_index.jsonl. Call it when a run ends (re-sealing later is fine)."""
    runs = (runs or runs_dir()).resolve()
    log = Path(path).resolve()
    try:
        rel = log.relative_to(runs)
    except ValueError as exc:
        raise ValueError(f"{path} is not under the runs folder {runs}") from exc
    key = key if key is not None else load_key()
    scan = _scan_chain(log, mac_key=key)  # never seal an unkeyed or re-chained log
    if scan.finding:
        raise ValueError(f"refusing to seal a broken chain: {scan.finding}")
    if not scan.hashes:
        raise ValueError(f"refusing to seal an empty run log: {path}")
    body = {
        "kind": SEAL_KIND,  # never mistaken for a verify document (no `pass` field either)
        "run": rel.as_posix(),
        "lines": len(scan.hashes),
        "final_hash": scan.hashes[-1],
    }

    def build(prev: str) -> dict[str, Any]:
        entry = {**body, "ts": utc_now_iso(), "prev_hash": prev}
        return sign({**entry, "hash": _index_hash(entry)}, key=key)

    return chained_append(runs / INDEX_NAME, build)


def _read_index(
    runs: Path, key: bytes, expect_head: str | None = None
) -> tuple[dict[str, dict[str, Any]], Finding | None, str | None]:
    """(latest seal per run log, the index's first problem, the index's head hash).

    Without `expect_head`, a deleted index or one rolled back to an older state can't be
    told apart from a genuine one; with it (the head published after an earlier run), it
    can: the published head must still be one of the index's lines.
    """
    base = runs.parent
    index = runs / INDEX_NAME
    shown = _display(index, base)
    lost = f"published index head {expect_head} not found (index deleted or rolled back)"
    if not index.exists():
        return {}, (Finding(shown, None, lost) if expect_head else None), None
    scan = _scan_chain(index, hash_of=_index_hash, base=base)
    if scan.finding:
        return {}, scan.finding, None
    seals: dict[str, dict[str, Any]] = {}
    for n, entry in enumerate(scan.lines, start=1):
        if entry.get("kind") != SEAL_KIND or not verify_sig(entry, key=key):
            return {}, Finding(shown, n, "seal entry has a bad or missing signature"), None
        seals[entry["run"]] = entry
    head = scan.hashes[-1] if scan.hashes else None
    if expect_head and expect_head not in scan.hashes:
        return seals, Finding(shown, None, lost), head
    return seals, None, head


def _check_seal(
    log: Path, scan: _Scan, seal: dict[str, Any] | None, base: Path, require_sealed: bool
) -> tuple[Finding | None, str]:
    shown = _display(log, base)
    if seal is None:
        if require_sealed:
            return Finding(shown, None, "not sealed (required; index deleted or never sealed)"), ""
        return None, f"{shown}: not sealed (a cut-off tail would not be detected)"
    sealed = seal["lines"]
    if len(scan.hashes) < sealed:
        why = f"sealed with {sealed} lines but has {len(scan.hashes)} (tail cut off)"
        return Finding(shown, None, why), ""
    if scan.hashes[sealed - 1] != seal["final_hash"]:
        return Finding(shown, sealed, "does not match the sealed final hash (log rewritten)"), ""
    extra = len(scan.hashes) - sealed
    return None, f"{shown}: {extra} lines after the last seal" if extra else ""


# --- whole tree --------------------------------------------------------------------------


def _selected(runs: Path, run: str | None) -> list[Path]:
    if run is None:
        return [runs]
    if not RUN_NAME.match(run):
        raise ValueError(f"bad run name {run!r}: use the folder name under runs/")
    picks = [p for p in (runs / run, runs / f"{run}.jsonl") if p.exists()]
    if not picks:
        raise ValueError(f"no run {run!r} under {runs}")
    return picks


def _walk(roots: list[Path], runs: Path) -> Iterator[Path]:
    for root in roots:
        if root.is_file():
            yield root
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path != runs / INDEX_NAME:
                yield path


def audit(
    runs: Path | None = None,
    run: str | None = None,
    key: bytes | None = None,
    expect_index_head: str | None = None,
    require_sealed: bool = False,
    allow_unkeyed: bool = False,
) -> AuditReport:
    """`require_sealed` (for finished runs): an unsealed log is a failure, not a note, so
    deleting the seal index can't make cut or re-hashed logs pass. `allow_unkeyed`: a log
    with no `mac` on any line (written before the chain was keyed) is a note, labelled
    "unkeyed (legacy)", instead of a failure."""
    runs = (runs or runs_dir()).resolve()
    roots = _selected(runs, run) if runs.exists() or run is not None else []
    files = list(_walk(roots, runs))
    logs = [p for p in files if p.suffix == ".jsonl"]
    docs = [p for p in files if p.name in SIGNED_DOCUMENTS]
    needs_key = bool(logs or docs) or (runs / INDEX_NAME).exists() or bool(expect_index_head)
    key = key if key is not None else (load_key() if needs_key else None)

    findings: list[Finding] = []
    notes: list[str] = []
    seals, index_finding, head = (
        _read_index(runs, key, expect_index_head) if key is not None else ({}, None, None)
    )
    if index_finding:
        findings.append(index_finding)
    for log in logs:
        scan = _scan_chain(log, base=runs.parent, mac_key=key, allow_unkeyed=allow_unkeyed)
        if scan.finding:
            findings.append(scan.finding)
            continue
        if scan.unkeyed:
            shown = _display(log, runs.parent)
            notes.append(f"{shown}: unkeyed (legacy): a rewrite before its seal is not detected")
        if index_finding:
            continue
        finding, note = _check_seal(
            log, scan, seals.get(log.relative_to(runs).as_posix()), runs.parent, require_sealed
        )
        findings += [finding] if finding else []
        notes += [note] if note else []
    findings += _missing_sealed_logs(runs, roots, seals)
    findings += [f for d in docs if (f := verify_document(d, key=key, base=runs.parent))]
    return AuditReport(
        not findings, len(logs), len(docs), tuple(findings), tuple(notes), index_head=head
    )


def _missing_sealed_logs(
    runs: Path, roots: list[Path], seals: dict[str, dict[str, Any]]
) -> list[Finding]:
    missing = []
    for rel in sorted(seals):
        path = runs / rel
        in_scope = any(path == r or r in path.parents for r in roots)
        if in_scope and not path.exists():
            missing.append(
                Finding(_display(path, runs.parent), None, "sealed run log is missing (deleted)")
            )
    return missing


# --- CLI ---------------------------------------------------------------------------------


@cache
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m verdict_common.audit")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("verify", help="re-check chains, seals and signatures")
    check.add_argument("--run", default=None, help="one run folder under runs/")
    check.add_argument("--runs-dir", type=Path, default=None)
    check.add_argument(
        "--expect-index-head",
        default=None,
        help="an index head published after an earlier run; it must still be in the index",
    )
    check.add_argument(
        "--require-sealed",
        action="store_true",
        help="fail on any run log that is not sealed (use once runs are finished)",
    )
    check.add_argument(
        "--allow-unkeyed",
        action="store_true",
        help="accept run logs written before the chain was keyed, labelled unkeyed (legacy)",
    )
    seal = sub.add_parser("seal", help="record a run log's final hash in chain_index.jsonl")
    seal.add_argument("log", type=Path)
    seal.add_argument("--runs-dir", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "seal":
            entry = seal_runlog(args.log, runs=args.runs_dir)
            print(f"sealed {entry['run']}: {entry['lines']} lines, {entry['final_hash'][:16]}…")
            return 0
        report = audit(
            runs=args.runs_dir,
            run=args.run,
            expect_index_head=args.expect_index_head,
            require_sealed=args.require_sealed,
            allow_unkeyed=args.allow_unkeyed,
        )
    except SigningKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for note in report.notes:
        print(f"note: {note}")
    for finding in report.findings:
        print(f"FAIL {finding}")
    if report.index_head:
        print(f"index head: {report.index_head}  (publish it; check with INDEX_HEAD=...)")
    if report.ok:
        print(f"OK: {report.checked_logs} run logs, {report.checked_docs} signed documents")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
