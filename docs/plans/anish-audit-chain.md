# ADD-06 Signed verify results and hash-chained run log: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (native, one session, whole-branch review at the end). Steps use checkbox (`- [ ]`) syntax.

**Goal:** The scorer and the approval page accept only verify results signed by the platform, and anyone can check that a run log wasn't edited after the fact.

**Architecture:** `verdict_common/signing.py` holds HMAC-SHA256 over canonical JSON with a 32-byte key in `.secrets/verify.key`. `verify/` signs every document it writes through one helper. `verdict_common/runlog.py` chains every line (`prev_hash`, `hash`) under an exclusive `flock`. `verdict_common/audit.py` re-checks chains, signatures and the signed `runs/chain_index.jsonl` seal of each run log.

**Tech Stack:** Python 3.12 stdlib (`hmac`, `hashlib`, `fcntl`, `secrets`), jsonschema, pytest, make.

**Spec:** ADD-06 (`06-signed-verdicts-hash-chain.md`, owner Anish). Branch `anish/audit-chain`, stacked on P3 (`anish/verify`, PR #11), because the documents to sign are written by P3's code.

## Global Constraints
- Key: `.secrets/verify.key`, 32 random bytes, mode 600, gitignored (already in `.gitignore`). Only platform code reads it.
- Signature field: `signature: {alg: "HMAC-SHA256", key_id, value}`, over canonical JSON (sorted keys, no whitespace, UTF-8) of the document minus `signature`.
- Chain: `prev_hash` is the previous line's `hash`, or `"GENESIS"` on line 1; `hash = sha256(prev_hash + canonical_json(line without hash))`.
- Schema changes are optional fields only (non-breaking, `schema_version` stays `0.1`), noted in `contracts/README.md`.
- Unsigned or bad documents count as **not verified**.
- `make audit-verify [RUN=<run>]` → `python -m verdict_common.audit verify`; prints OK or the first bad line/document with the reason.
- Tests never read the real `.secrets/verify.key`.

## Review Focus
1. **A run log whose tail is cut off.** A chain can't show deleted trailing lines, so the seal must catch it. Test: `test_truncated_tail_caught_by_seal`.
2. **The key file is missing or group/world-readable.** Expect a loud error that names `make keys`, never a silent "not verified" for everything. Tests: `test_missing_key_raises`, `test_loose_mode_rejected`.
3. **A legacy or partly written last line when appending.** Refuse to chain onto it (raise) instead of starting a new GENESIS mid-file. Test: `test_append_after_unchained_line_raises`.
4. **The agent copies a valid signature from another document, or changes `pass` and keeps the signature.** Both must fail. Tests: `test_signature_transplant_rejected`, `test_flip_pass_breaks_signature`.
5. **A non-ASCII or float field round-tripped through the file.** The signature must still verify after `json.loads`. Test: `test_roundtrip_through_file_unicode_float`.

---

### Task 1: Signing module and `make keys`
**Files:** Create `verdict_common/signing.py`, `verdict_common/tests/test_signing.py`, `platform/audit-chain.mk`. Modify `platform/platform.mk` (one include), root `conftest.py` (session-autouse temporary key via `VERDICT_VERIFY_KEY`).

**Interfaces (produces):**
- `canonical_json(obj) -> bytes`: `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")`
- `key_path() -> Path`: `$VERDICT_VERIFY_KEY`, else `$VERDICT_SECRETS_DIR/verify.key`, else `<repo>/.secrets/verify.key`
- `generate_key(path: Path | None = None) -> Path`: idempotent, `O_CREAT|O_EXCL`, mode 0600, directory 0700
- `load_key(path=None) -> bytes`: raises `SigningKeyError` if missing, not 32 bytes, or mode & 0o077
- `key_id(key: bytes) -> str`: first 16 hex characters of sha256(key)
- `sign(doc: dict, key=None) -> dict`: returns a new dict; any existing signature is replaced
- `verify_sig(doc, key=None) -> bool`: never raises for a bad document; raises `SigningKeyError` only when the key can't be loaded
- `verified_pass(doc, key=None) -> bool`: `verify_sig(doc)` and `doc.get("pass") is True` (the scorer helper)
- `load_signed(path, key=None) -> dict | None`: returns the document only if its signature is valid
- `write_signed_json(path, doc, key=None) -> dict`: signs, then writes atomically (tmp file + replace) with indent 2
- CLI: `python -m verdict_common.signing keygen`

- [ ] Tests: round trip; every top-level and nested field change breaks the signature; unsigned → False; wrong alg / key_id / value → False; signature transplant; non-dict input → False; missing key raises; loose mode raises; keygen is idempotent and sets mode 0600; Unicode and float round trip through a file; `verified_pass` is False for unsigned `pass: true`.
- [ ] Run them and see them fail. Implement. Run them and see them pass. Commit `feat(signing): HMAC-signed documents and make keys`.

### Task 2: Hash-chained `append_runlog`
**Files:** Modify `verdict_common/runlog.py`, `contracts/runlog.schema.json` (optional `prev_hash` `^(GENESIS|[0-9a-f]{64})$`, `hash` `^[0-9a-f]{64}$`), `verdict_common/tests/test_runlog.py`. Create `verdict_common/tests/test_runlog_chain.py`.

**Interfaces (produces):** `GENESIS = "GENESIS"`; `line_hash(line: dict) -> str` (sha256 over `prev_hash + canonical_json(line minus hash)`); `append_runlog` unchanged in signature, returns the line with `prev_hash` and `hash`; raises `RunlogValidationError` if a caller passes `prev_hash` or `hash`; if the last line is damaged (no valid hash, or torn) it chains onto sha256 of that line's raw bytes and logs a warning (changed after review: never block a platform writer); audit reports the damaged line.
- Lock: open the file in `a+b`, take `fcntl.flock(LOCK_EX)`, read the last line by seeking back from the end, write one line, flush and fsync, unlock.

- [ ] Tests: first line is GENESIS; second line's `prev_hash` equals the first line's `hash`; `line_hash` recomputes the stored hash; caller-supplied `hash` is rejected; appending after an unchained line raises; 4 processes × 500 lines (multiprocessing spawn) produce a valid chain of 2000 lines.
- [ ] Fail, implement, pass. Commit `feat(runlog): hash-chain every line under a file lock`.

### Task 3: Audit verifier, seal, `make audit-verify`
**Files:** Create `verdict_common/audit.py`, `verdict_common/__main__` not needed (`python -m verdict_common.audit`), `verdict_common/tests/test_audit.py`, `verdict_common/tests/test_forgery.py`. Modify `platform/audit-chain.mk`.

**Interfaces (produces):**
- `Finding(path: str, line: int | None, reason: str)`
- `verify_chain(path) -> Finding | None`: first bad line (1-based)
- `verify_document(path, key=None) -> Finding | None`
- `seal_runlog(path, runs_dir=None, key=None) -> dict`: appends a chained and **signed** entry `{run, lines, final_hash, ts}` to `runs/chain_index.jsonl`; `run` is the path relative to `runs_dir`
- `audit(runs_dir=None, run=None, key=None) -> AuditReport(ok, checked_logs, checked_docs, findings, notes)`; `run` limits the check to `runs/<run>/`
- Documents checked: `verify.json`, `undo.json`, `apply.json`, `fixtest.json` anywhere under the selected runs. Logs checked: every `*.jsonl` except the top-level `chain_index.jsonl`, which is checked as its own chain plus signatures.
- Seal check: the latest index entry for a log must match `hash` and `lines` at that position. More lines than sealed → a note (unsealed tail), not a failure. A log with no seal → a note.
- CLI: `verify [--run R] [--runs-dir D]` prints `OK: N logs, M documents` and exits 0, or `FAIL <path>:<line>: <reason>` and exits 1. `seal <path>`.
- Make: `audit-verify` (`RUN=` optional), `audit-seal` (`LOG=`).

- [ ] Tests: edit, delete, reorder and insert each reported with the exact line number; first line deleted → line 1 "expected GENESIS"; truncated tail caught by the seal; forged index entry caught by its signature; document checks (unsigned, edited, transplanted); CLI exit codes. Forgery suite: the attacks ADD-05 can reuse (`unsigned pass:true`, `flip pass`, `guess key`, `copy signature`, `rewrite log and rehash`).
- [ ] Fail, implement, pass. Commit `feat(audit): verify chains, signatures and run seals`.

### Task 4: Sign verify outputs
**Files:** Modify `verify/runner.py` (`write_result`), `verify/rollback.py` (`_write`), `verify/apply.py` (via `rollback._write` / its own `_write`), `contracts/verify.schema.json`, `contracts/undo.schema.json`, `contracts/apply.schema.json` (optional `signature`, inlined `$defs/signature`), `contracts/examples/verify.example.json`, `verify/tests/` (one test per document type: the written file passes `verify_sig`).
- [ ] Fail, implement (sign → validate the signed document → write with `write_signed_json`), pass. Run the whole `make test`. Commit `feat(verify): sign verify, undo and apply documents`.

### Task 5: Docs and notes
**Files:** Create `docs/platform/audit-chain.md` (threat model, how to verify, red-team hook). Modify `contracts/README.md`, `verdict_common/README.md`, `docs/platform/requests.md` (Sid: approval page calls `verified_pass`; Abhinav and Sid: write run-log lines only with `append_runlog`; P5 scorer and P7 `fixtest.json`: use `verified_pass` and `write_signed_json`; P5 runner calls `seal_runlog` at the end of a run).
- [ ] Commit `docs: audit chain threat model and cross-owner notes`.

### Task 6: Real run and finish
- [ ] `make keys`; a real verify run on kind-verdict through the cluster lock; `make audit-seal`; `make audit-verify`, showing the output; tamper a copy and show it is caught.
- [ ] `make lint test`; code review (`superpowers:requesting-code-review`, then `codex-review:code`); fix; push; open a PR stacked on `anish/verify`.
