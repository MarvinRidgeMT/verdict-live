# contracts/ (drafted by Anish; Sid finalizes with the team)

JSON Schemas (draft 2020-12) for the data passed between components, plus one realistic example each in `examples/`. Every schema is **DRAFT v0.1** until the team signs off. `tests/test_contracts.py` validates every `examples/<name>.*.json` against `<name>.schema.json`.

| Contract | Producer → consumer | What it is |
|---|---|---|
| `incident.schema.json` | Anish (`incident/`) → Abhinav, Sid | Evidence snapshot built from an Alertmanager webhook: alerts, pods, events, log and trace **pointers** (not log text), recent manifest commits, cluster HEAD. |
| `runlog.schema.json` | everyone → eval harness (`eval/`) | One JSON line per tool or model call that matters for evaluation: tokens, cost, latency, args digest, result summary, and an `evidence_id` that verdicts cite. Write it with `verdict_common.runlog.append_runlog`. |
| `verdict.schema.json` | Sid (agent) → Anish (gate, verify, eval) | The agent's answer: a conformal cause set (labels from `faults/causes.yaml`) at a coverage level, a decision, an optional fix as a unified diff against `platform/manifests/`, approval state, and claims that each cite evidence IDs. |
| `verify.schema.json` | Anish (`verify/`) → gate, undo, eval | Result of the independent health checks after a fix. `pass: false` means revert. |
| `guard.schema.json` | Abhinav (`guard/`) → Sid (safety gate), eval | SIE policy-guard verdict for one proposed write: opir scores per label, which deterministic rules fired, `decision` allow / block / ask_human, `threshold_version`, `reason` (`policy_match`, `guard_unavailable` when it failed closed). Carried in the run-log line's `extra.guard_verdict`; that line's `evidence_id` equals the verdict's. |

## Conventions
- IDs are opaque: `<prefix>-<12 hex>` from `verdict_common.ids.new_id`. Never derive them from fault names. The contracts fix the prefix per field so IDs can't be swapped by mistake: `incident_id` → `new_id("inc")`, `run_id` → `new_id("run")`, `evidence_id` / `evidence_ids` → `new_id("ev")`. Other IDs may use any 2–8 character prefix.
- `verify.pass` is true if and only if every check passed; the schema enforces it.
- Timestamps are UTC ISO-8601. Run-log `ts` always has milliseconds and a `Z` suffix.
- `tier` is a string everywhere: `"0"`, `"1"` (plus `"baseline"`, `"platform"` in the run log).
- Nothing in any contract may reveal ground truth: no fault names in IDs, labels, annotations, commit messages or summaries.
- **Signatures and chains (ADD-06, non-breaking):** `verify`, `undo`, `apply` and `resync` documents may carry an optional `signature: {alg: "HMAC-SHA256", key_id, value}` added by the platform (`verdict_common.signing`). Consumers treat unsigned or bad documents as **not verified** (`verified_pass(doc, incident_id=...)`). Run-log lines may carry optional `prev_hash` and `hash` fields, set only by `append_runlog`. See `docs/platform/audit-chain.md`.

## The rule
**Bump `schema_version` on any breaking change and tell the team** (renamed or removed fields, new required fields, narrower types or enums). Adding an optional field is not breaking. Update the example and run `make test` in the same commit.
