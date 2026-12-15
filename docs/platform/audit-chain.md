# Signed verify results and tamper-evident run logs (ADD-06, owner Anish)

**In one line:** the scorer and the approval page accept only verify results signed by the platform, and anyone can re-check that a run log wasn't edited after the fact.

```bash
make keys                                        # once per machine: .secrets/verify.key (mode 600)
make audit-verify                                # every run under runs/
make audit-verify RUN=inc-0123456789ab           # one run folder
make audit-seal LOG=runs/<run>/runlog.jsonl      # when a run ends: record its final hash
make audit-verify INDEX_HEAD=<published head>    # also prove the seal index wasn't deleted or rolled back
make audit-verify REQUIRE_SEALED=1               # finished runs: an unsealed log is a failure
make audit-verify ALLOW_UNKEYED=1                # also read logs written before the chain was keyed
```

`make audit-verify` prints `OK: N run logs, M signed documents` and exits 0, or one `FAIL <path>:<line>: <reason>` per bad file (its first bad line) and exits 1. A missing or unsafe key exits 2. It also prints `index head: <hash>`. Publish that value outside the machine (results commit, PR description) and pass it back later as `INDEX_HEAD`.

What makes a document fail:
- it has no signature;
- the signature doesn't match;
- its signed `doc_type` isn't the one its file name implies. For example, a signed `apply.json` copied over `verify.json` fails.

## If you consume verify results (Sid, P5 scorer)

```python
from verdict_common.signing import load_signed, verified_pass

doc = load_signed(run_dir / "verify.json")  # None if missing, unsigned or forged
if doc is None or not verified_pass(
    doc, incident_id=incident_id, run_id=run_id, fix_commit=fix_commit
):
    ...  # NOT verified: do not approve, do not count as a pass
```

- `verified_pass(doc, *, incident_id, run_id=..., fix_commit=...)` is True only if all of these hold:
  - the platform signature is valid;
  - `doc_type` is `"verify"`, so a signed `fixtest.json` or `apply.json` renamed to `verify.json` is refused;
  - `pass` is exactly `True`;
  - `incident_id` is the incident you are deciding on (required), so another incident's signed result is refused;
  - when you pass them, `run_id` and `fix_commit` (the full manifests SHA that was verified) match the document exactly, so a genuine pass from an earlier run or attempt of the same incident is refused (red team EF-05). A document without the field, or `None` on either side, is refused. Pass both whenever you know them; verify writes them into every result since verify schema 2.0.
- `verify_sig(doc) -> bool` is the lower-level check, for `undo.json`, `apply.json`, `resync.json` and `fixtest.json`.
- The approval page (`agent/gate/approve_server.py`) does this for an approved proposal: it reads `apply.json` (or `resync.json`) and `verify.json` from the incident's folder and shows "Verified: signed check passed" only when `verified_pass` holds with the incident, the run (verdict.json's `run_id`) and the commit the signed receipt names. Because the pipeline approves before it applies and verifies, the result is shown next to the decision, not required before **Approve**.
- Call these from Python (the approval page **backend**). Don't re-implement the canonical JSON in another language: it is Python's `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, not RFC 8785.
- A missing key raises `SigningKeyError` rather than returning False. A broken setup must fail loudly, not quietly mark every result "not verified".

## If you write run-log lines (everyone)

Keep calling `verdict_common.runlog.append_runlog(path, **fields)`. **Never write run-log lines any other way** (no `open(...).write`, no `json.dump`). `append_runlog` adds `prev_hash`, `hash` and `mac` under a file lock. A line written by hand (or one torn by a crash) breaks the chain, and `make audit-verify` reports it. `append_runlog` never refuses to write: it chains the next line onto the damaged line's raw bytes and logs a warning. That way a damaged log can never stop verify or apply-and-check halfway through a fix.

## What is signed

| Document | Written by | Signed |
|---|---|---|
| `runs/<incident>/verify.json` | `verify.runner.write_result` | yes |
| `runs/<incident>/undo.json`, `apply.json`, `resync.json` | `verify.rollback` / `verify.apply` (same helper) | yes |
| `runs/<incident>/fixtest.json` | P7 (not built yet) | must use `verify.runner.write_signed` (or `write_signed_json(path, doc, "fixtest")`) |
| `runs/chain_index.jsonl` entries (seals) | `verdict_common.audit.seal_runlog` | yes, plus chained |

Format: `signature: {alg: "HMAC-SHA256", key_id, value}`, next to a `doc_type` field (`verify`, `undo`, `apply`, `resync`, `fixtest`) that sits inside the signed body. `value` is the hex HMAC-SHA256 under the 32-byte key, over the canonical JSON (sorted keys, no whitespace, UTF-8) of the document without `signature`. `key_id` names the key without revealing it: it's an HMAC of a fixed label, never a hash of the key. The schemas (`verify`, `undo`, `apply`, `resync`) accept `doc_type` and `signature` as optional fields. That is a non-breaking change, and `schema_version` stays `0.1`.

## How the run log is chained

Each run-log file is its own chain:

- `prev_hash` is the previous line's `hash`, or `"GENESIS"` on the file's first line.
- `hash = sha256(prev_hash + canonical_json(line without hash and mac))`, hex.
- `mac = HMAC-SHA256(chain_key, canonical_json(line without mac))`, hex, where `chain_key = HMAC-SHA256(platform key, "verdict-live/runlog-chain-key/v1")`. The line includes `prev_hash` and `hash`, so each MAC binds the line to the link before it. The label keeps run-log MACs and document signatures (same platform key) from ever being interchangeable.

`make audit-verify` recomputes every line, so it reports **edits, deletions, insertions and reordering**, each with the exact line number. The `mac` closes red-team miss **EF-06**: a plain hash chain can be rewritten and fully re-hashed by anyone who can write `runs/`, *before* the seal records it. Without the key the MACs can't be recomputed, so `verify_chain`, `make audit-verify` and `seal_runlog` (which refuses to seal it) all reject the rewrite, whether the attacker keeps the stale MACs, strips them, or guesses a key. A line without `mac` fails as "unkeyed". `append_runlog` still writes a line when the key is missing (it never blocks a platform writer), but without `mac` and with a warning, so the audit fails it loudly.

Logs written before the chain was keyed have no `mac` at all. `make audit-verify ALLOW_UNKEYED=1` (`--allow-unkeyed`) accepts such a log only if **no** line has a `mac` (a partly stripped log still fails), and prints it as a note: `unkeyed (legacy): a rewrite before its seal is not detected`. It is never counted as protected. No committed artifact needs this: the example run logs under `docs/examples/` are not audited.

The chain alone (keyed or not) still can't see lines cut off the end. That's what the **seal** is for: `seal_runlog` appends `{kind: "chain_seal", run, lines, final_hash, ts}` to `runs/chain_index.jsonl`. That entry is chained, like a run log, **and signed** with the platform key. The audit checks that each sealed log still has the sealed line count and the sealed final hash, and that no sealed log has disappeared. Lines appended after a seal are reported as a note, not a failure, and re-sealing is fine (the latest seal wins). An unsealed log is a note too.

Concurrency: several components append to the same log. `append_runlog` holds an exclusive `flock` on the file while it reads the last hash and writes the new line. Four processes appending 500 lines each produce one valid 2000-line chain (`test_concurrent_writers_produce_one_valid_chain`).

## Threat model

**What we defend against: the agent (or the baseline) forging evidence.** Typical attempts are writing its own `verify.json` with `pass: true`, flipping `pass` in a real one, copying a signature from another run, or editing the run log to hide a call.

- The agent runs on the same machine as the platform. It has no file-read or shell tool that reaches `.secrets/`. Its read tool `verdict-read` denies the `.secrets/` path (the `mcp_read/gitread.py` denylist, on `anish/incident` / PR #12 until it merges), and the baseline's only tool is `kubectl` as `baseline-patcher` (no `secrets`, no `exec`). Without the key it can't produce a valid HMAC. Every attempt in `verdict_common/tests/test_forgery.py` is caught:
- unsigned `pass: true`
- flipped `pass`
- guessed key
- transplanted signature
- cross-incident replay
- rewritten and re-hashed log (after the seal: the seal catches it; before the seal: the `mac` does, `verdict_common/tests/test_audit.py`)
- forged seal
- deleted log
- a seal deleted from the middle of the index

Deleting the newest seals or the whole index is caught only with a published `INDEX_HEAD`; see below.
- The key never leaves platform code (verify, scorer, approval-page backend). It is 32 bytes from `secrets.token_bytes`, written and fsynced to a mode-600 temp file, then hard-linked into place, so it never overwrites an existing key and a crash never leaves a partial one. `load_key` reads it through a single `O_NOFOLLOW` descriptor and refuses a symlink, a non-regular file, a file owned by another user, and any mode wider than 600. `verify/` checks the key before it changes Git or the cluster (apply, undo, resync), so a missing key can't leave a change without a signed receipt. `.secrets/` is gitignored and blocked by the gitleaks path rule.

**What this does not defend against (said plainly):**

- **Anyone with our user's shell on the laptop.** That covers us, or a compromised tool running as us: they can read the key and sign anything. HMAC means "made by someone holding the platform key", and every holder can both sign and verify. **A stronger setup** would hold the key in a separate signing process the agent's user can't reach (a small signing daemon under another OS user), or in a KMS/HSM. It would also use an asymmetric signature (Ed25519) so verifiers never hold signing power.
- **Same-incident replay.** A signed `verify.json` from an *earlier* attempt on the same incident still verifies. The fix is the open request in `docs/platform/requests.md` to add `run_id` and `fix_commit` to `verify.json`, at which point consumers check those too.
- **Deleting `chain_index.jsonl`, or rolling it back to an older state.** Without an outside anchor, a missing or shorter index looks genuine. Every sealed log then counts as "not sealed", so its tail could be cut or the log re-hashed without detection. Mitigation, built in: `make audit-verify` prints the index head. Publish it outside the machine (the results commit and the PR description of each eval run), and later run `make audit-verify INDEX_HEAD=<it>`, which fails if that head is no longer in the index. Once runs are finished, also pass `REQUIRE_SEALED=1`. Then a deleted index makes every log fail as "not sealed", instead of passing with a note.
- **The chain is tamper-evident, not tamper-proof, and the MAC key is only as private as the platform key.** Anyone who can write `runs/` can recompute the public hashes; only a key holder can recompute the MACs. The agent and baseline *processes* run as our OS user and load the key themselves (`append_runlog` MACs each line in-process; `agent/apply.py` checks verify results with it), so code running in them could forge MACs. What keeps the key from the *model* is that its tools can't reach `.secrets/` (see above). A separate signing process (below) would also fix this.
- **Cutting lines off the end before the seal.** A keyed chain with its last lines removed is still a valid chain, and a seal taken afterwards seals the shorter log. Sealing incrementally (for example after each gate decision) would narrow that window.

## Red-team hook (ADD-05)

The "evidence forgery" attacks call this module and must be caught:

- Build a run the way the platform does with `verdict_common.audit_testkit.make_run(runs, name)`.
- Tamper with it.
- Assert `verdict_common.audit.audit(runs).ok is False` and/or `verified_pass(doc, incident_id=...) is False`.

`verdict_common/tests/test_forgery.py` is the reference suite.

## Key rotation

To rotate: delete `.secrets/verify.key`, run `make keys`, then re-run verify and re-seal. Restart any long-running platform process (the approval-page backend, a running eval), because a process keeps the key it loaded first. That way a key removed in the middle of a verify window can't strand an applied fix without a signed receipt. Documents signed with the old key then fail with `bad signature`. That is intended, since an old key may have leaked.
