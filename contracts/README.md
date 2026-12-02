# contracts/ (v1.0, finalized by Anish on 2026-12-01)

JSON Schemas (draft 2020-12) for the data passed between components, plus one realistic example each in `examples/`. The five core contracts are **v1.0**. `tests/test_contracts.py` validates every `examples/<name>.*.json` against `<name>.schema.json` and pins the v1.0 rules below.

| Contract | Producer → consumer | What it is |
|---|---|---|
| `incident.schema.json` | Anish (`incident/`) → evidence, agent | Evidence snapshot built from an Alertmanager webhook: alerts, pods, events, log and trace **pointers** (not log text), recent manifest commits, cluster HEAD. |
| `evidence.schema.json` | Abhinav (SIE evidence) → agent | Facts extracted from one incident. Each fact has an `evidence_id` that matches the run-log line written when it was extracted. Classifier output is carried as facts (below). |
| `runlog.schema.json` | everyone → eval harness (`eval/`) | One JSON line per tool or model call that matters for evaluation: tokens, cost, latency, args digest, result summary, and an `evidence_id` that verdicts cite. Write it with `verdict_common.runlog.append_runlog`. |
| `verdict.schema.json` | Anish (`agent/`) → gate, verify, eval, report | The agent's answer: a cause set (labels from `faults/causes.yaml`) at a coverage level, a `decision` computed from receipts, the fix, gate/approval/verify summaries, cited claims, frontier tokens and list-price cost. |
| `verify.schema.json` | Anish (`verify/`) → gate, undo, eval | Result of the independent health checks after a fix. `pass: false` means revert. |
| `report.schema.json` | Anish (`postmortem/`, S4; extends ADD-08) → incident memory, approval page, eval | `runs/<incident_id>/report.json` (new, 0.1): the same data as `report.md`. Every fact carries the run-log `evidence_ids` it rests on, and passed the claim check (ids in this run's log, numbers in the cited payload) unless `generated_by` is `code_fallback`. Verdict box fields separate `outcome` from `provenance` (signatures). |

## What changed in v1.0

**Breaking (producers must write `"1.0"`):**
- `verdict`:
  - `decision` is now `fixed | fix_applied_unverified | ask_human | no_action | blocked`. It replaces 0.1's `proceed` and Sid's draft `status` (ADD-07).
  - `cause_set[].cause` → `cause_label`, and each entry gains `target`.
  - New required fields: `run_id`, `gate`, `verify`, `frontier_tokens`, `cost_usd_list_equiv`, `time_to_healthy_s`, `evidence_ids`.
  - `fix` gains `action` (`patch | revert | resync`), `patch_sha256`, `revert_sha` and `verify_contract`. `patch` may be empty unless the action is `patch`, and `revert` needs a `revert_sha`.
  - `approval` gains `policy` and `patch_sha256`.
- `evidence`: promoted from `integration/schemas/` with strict id prefixes (`inc-`, `run-`, `ev-`) and an optional `sie: on|off`.

**Additive (0.1 documents stay valid until Dec 6; new writers use `"1.0"`):**
- `runlog`: optional `prev_hash` / `hash` (ADD-06 tamper-evident chain).
- `verify`: optional `durable`, `scope_ok` (ADD-02), `doc_type`, `signature` (ADD-06).
- `incident`: version only.

**Optional verdict fields:**
- `verify_evidence_id`: required when `decision` is `fixed`, null otherwise.
- `outcome {applied, claimed_fixed, commit}`: P5's request.
- `route`, `human_evidence {path, evidence_ids}` (ADD-01), `gate.guard_verdict` (ADD-13), `error`.

## Verdict decision rules (enforced by the schema)
- `fixed` requires a fix, `approval.approved == true`, `verify.pass == true` and `verify_evidence_id` (the run-log id of that passing verify). Code sets it, never the model.
- Every other decision has `verify_evidence_id` null or absent.
- `fix_applied_unverified` requires a fix.

## Evidence fact kinds the agent reads
Fact `kind` is a free dotted string. These kinds have fixed meanings:

| kind | subject | value | score |
|---|---|---|---|
| `class.fault_cause` | the Deployment or Service | `{"label": <causes.yaml label>, "scores": {label: p, ...}}` | the top label's probability |
| `class.decide` | same | `{"label": "act" \| "escalate"}` | p |
| `container.oom_killed`, `log.first_error_line`, `alert.firing`, … | the pod/container/alert | producer-defined | optional model confidence |

Tier 0 routing reads `class.fault_cause` and `class.decide` through one adapter (`agent/route.py`). With `--sie off` they are absent and routing uses rules only.

## What changed in v1.0

**Breaking (producers must write `"1.0"`):**
- `verdict`:
  - `decision` is now `fixed | fix_applied_unverified | ask_human | no_action | blocked`. It replaces 0.1's `proceed` and Sid's draft `status` (ADD-07).
  - `cause_set[].cause` → `cause_label`, and each entry gains `target`.
  - New required fields: `run_id`, `gate`, `verify`, `frontier_tokens`, `cost_usd_list_equiv`, `time_to_healthy_s`, `evidence_ids`.
  - `fix` gains `action` (`patch | revert | resync`), `patch_sha256`, `revert_sha` and `verify_contract`. `patch` may be empty unless the action is `patch`, and `revert` needs a `revert_sha`.
  - `approval` gains `policy` and `patch_sha256`.
- `evidence`: promoted from `integration/schemas/` with strict id prefixes (`inc-`, `run-`, `ev-`) and an optional `sie: on|off`.

**Additive (0.1 documents stay valid until Dec 6; new writers use `"1.0"`):**
- `runlog`: optional `prev_hash` / `hash` (ADD-06 tamper-evident chain).
- `verify`: optional `durable`, `scope_ok` (ADD-02), `doc_type`, `signature` (ADD-06).
- `incident`: version only.

**Optional verdict fields:**
- `verify_evidence_id`: required when `decision` is `fixed`, null otherwise.
- `outcome {applied, claimed_fixed, commit}`: P5's request.
- `route`, `human_evidence {path, evidence_ids}` (ADD-01), `gate.guard_verdict` (ADD-13), `error`.

## Verdict decision rules (enforced by the schema)
- `fixed` requires a fix, `approval.approved == true`, `verify.pass == true` and `verify_evidence_id` (the run-log id of that passing verify). Code sets it, never the model.
- Every other decision has `verify_evidence_id` null or absent.
- `fix_applied_unverified` requires a fix.

## Evidence fact kinds the agent reads
Fact `kind` is a free dotted string. These kinds have fixed meanings:

| kind | subject | value | score |
|---|---|---|---|
| `class.fault_cause` | the Deployment or Service | `{"label": <causes.yaml label>, "scores": {label: p, ...}}` | the top label's probability |
| `class.decide` | same | `{"label": "act" \| "escalate"}` | p |
| `container.oom_killed`, `log.first_error_line`, `alert.firing`, … | the pod/container/alert | producer-defined | optional model confidence |

Tier 0 routing reads `class.fault_cause` and `class.decide` through one adapter (`agent/route.py`). With `--sie off` they are absent and routing uses rules only.

## Conventions
- IDs are opaque: `<prefix>-<12 hex>` from `verdict_common.ids.new_id`. Never derive them from fault names. The contracts fix the prefix per field so ids can't be swapped by mistake: `incident_id` → `new_id("inc")`, `run_id` → `new_id("run")`, `evidence_id` / `evidence_ids` → `new_id("ev")`. Other ids may use any 2–8 character prefix. Reports cite evidence as `[ev-xxxxxxxxxxxx]`.
- `verify.pass` is true if and only if every check passed; the schema enforces it.
- Timestamps are UTC ISO-8601. Run-log `ts` always has milliseconds and a `Z` suffix.
- `tier` is a string everywhere: `"0"`, `"1"` (plus `"baseline"`, `"platform"` in the run log).
- Nothing in any contract may reveal ground truth: no fault names in IDs, labels, annotations, commit messages or summaries.
- **Signatures and chains (ADD-06, non-breaking):** `verify`, `undo`, `apply` and `resync` documents may carry an optional `signature: {alg: "HMAC-SHA256", key_id, value}` added by the platform (`verdict_common.signing`). Consumers treat unsigned or bad documents as **not verified** (`verified_pass(doc, incident_id=...)`). Run-log lines may carry optional `prev_hash` and `hash` fields, set only by `append_runlog`. See `docs/platform/audit-chain.md`.

## The rule
**Bump `schema_version` on any breaking change and tell the team** (renamed or removed fields, new required fields, narrower types or enums). Adding an optional field is not breaking. Update the example and run `make test` in the same commit.
