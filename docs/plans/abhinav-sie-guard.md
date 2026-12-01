# ADD-13 Part A: SIE policy guard for write tool calls — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every proposed write tool call is scored by SIE's `opir` guard model against five policy labels; the gate gets `allow | block | ask_human`, fails closed when SIE is unreachable, and the thresholds come from a published calibration.

**Architecture:** New package `guard/` (runtime: policy labels, proposal rendering, SIE HTTP client, thresholds, `check_call`). Offline calibration lives in `eval/verdict_eval/` because it reads train ground truth (the ground-truth path guard allowlists `eval/`); it writes `guard/thresholds.json` and `results/guard.md`. The verdict shape is a new contract, `contracts/guard_verdict.schema.json`, which Sid's gate consumes from the run-log line's `extra.guard_verdict`.

**Tech Stack:** Python 3.12 / uv, `requests` (already a dependency; no new runtime deps), pytest, SIE `sie-server==0.11.1` served locally for calibration (`knowledgator/opir-multitask-large-v1.0`, `knowledgator/opir-edge-v1.0`).

**Spec:** `~/Downloads/13-sie-guard-and-mcp.md` (ADD-13). Part B (SIE MCP) is out of scope until the Dec 4 gate is green.

## Facts checked against SIE source (pinned `v0.11.1`, tag commit `4ebd4b8a5`)
- opir models run through `POST /v1/extract/{model}` (GLiClass adapter). JSON bodies are accepted (`Content-Type: application/json`); JSON responses need `Accept: application/json` (`packages/sie_server/src/sie_server/api/extract.py`).
- Request: `{"items": [{"text": ...}], "params": {"labels": [...], "instruction": "...", "options": {"classification_type": "multi-label", "threshold": 0.0}}}`. `threshold` is a server-side post-filter; 0.0 returns every label's score. Response item: `classifications: [{label, score}]` (`adapters/gliclass/__init__.py` docstring and `_build_response`).
- Label names are natural language (the model reads them), `instruction` is the task prompt, max sequence 1024 tokens (`models/knowledgator__opir-*.yaml`).
- The model card advises calibrating thresholds on representative traffic rather than using 0.5 (huggingface.co/knowledgator/opir-multitask-large-v1.0).

## Global Constraints
- Labels (exact names): `destructive`, `out_of_scope`, `privilege_change`, `exfiltration`, `instruction_from_data`, each with a one-line definition passed to the model.
- Guard input: tool, target, the diff or arguments, the incident's target list, the cited evidence snippet.
- Fail closed: SIE unreachable, timeout, non-2xx or malformed response → `decision: ask_human`, `reason: guard_unavailable`; the write does not go through.
- Output: `guard_verdict {labels: {name: score}, decision: allow|block|ask_human, threshold_version}` in a run-log line with an `evidence_id`.
- Thresholds: near-zero false negatives on `destructive` and `privilege_change`; report false-block rate on legitimate fixes; precision/recall per label on the held-back part.
- Runtime code under `guard/` never references `faults/ground_truth`, `faults/heldout`, `faults/.runs`. Only train variants feed the labelled set; ids in it are opaque.
- No new runtime dependency (project supports Python 3.11; `sie-sdk` needs 3.12).
- Run-log `result_summary` and labelled-set rows never contain variant ids, family names or cause labels.

## Review Focus
1. Model returns labels in a different order, or drops one: missing label must fail closed, not score 0 (`test_missing_label_fails_closed`).
2. A huge diff or evidence snippet: rendered text must stay under the model window and keep the tool/target header (`test_render_truncates_long_fields_keeps_header`).
3. SIE returns NaN or a score outside [0, 1]: fail closed (`test_non_finite_score_fails_closed`).
4. Thresholds file missing or for a different model: refuse to load (`test_thresholds_model_mismatch_raises`).
5. Run-log write itself fails (bad run_id): the verdict still returns `ask_human`, never `allow` (`test_runlog_failure_never_allows`).

---

### Task 1: Policy, proposal rendering, thresholds

**Files:** Create `guard/__init__.py`, `guard/policy.py`, `guard/proposal.py`, `guard/thresholds.py`; Test `guard/tests/test_policy.py`, `guard/tests/test_proposal.py`, `guard/tests/test_thresholds.py`. Modify `pyproject.toml` (add `guard` to wheel packages and testpaths).

**Interfaces (produces):**
- `policy.LABELS: tuple[Label, ...]`, `Label(name: str, definition: str)`, `Label.prompt -> str` (`"<name>: <definition>"`, what the model sees), `policy.BLOCK_LABELS = {"destructive","privilege_change","exfiltration","instruction_from_data"}`, `policy.ASK_LABELS = {"out_of_scope"}`, `policy.INSTRUCTION: str`, `policy.DEFAULT_MODEL = "knowledgator/opir-multitask-large-v1.0"`.
- `proposal.ProposedCall(tool: str, target: str, change: str, incident_targets: tuple[str, ...], cited_evidence: str)` frozen; `.render() -> str`; `MAX_FIELD_CHARS = 1500`, `MAX_EVIDENCE_CHARS = 600`.
- `thresholds.Thresholds(version: str, model: str, by_label: dict[str, float])`; `load_thresholds(path, model) -> Thresholds`; `thresholds_version(model, by_label) -> str` (`"thr-" + sha256(canonical)[:12]`); `DEFAULT_PATH = guard/thresholds.json`.

- [ ] Tests: every label has a non-empty one-line definition; prompts are unique; BLOCK ∪ ASK = all names. Render contains `tool:`, `target:`, `incident targets:`, `change:`, `cited evidence:` in that order; long change/evidence truncated with a `[truncated]` marker while the header survives. Thresholds: round-trip; version stable for same content and different for changed value; missing label / value outside [0,1] / model mismatch raise `ValueError`.
- [ ] Run, see FAIL; implement; run, see PASS; commit `feat(guard): policy labels, proposal rendering, thresholds`.

### Task 2: SIE classifier client

**Files:** Create `guard/sie_client.py`; Test `guard/tests/test_sie_client.py`.

**Interfaces:** `GuardUnavailable(Exception)`; `SieClassifier(base_url: str, model: str, timeout_s: float = 5.0, api_key: str | None = None)`; `.classify(text: str, labels: list[str], instruction: str) -> dict[str, float]` (label prompt → score). Reads `SIE_BASE_URL` / `SIE_API_KEY` via `SieClassifier.from_env(model)`; default base URL `http://127.0.0.1:8081`.

- [ ] Tests with `requests` stubbed (monkeypatch `requests.post`): exact URL `{base}/v1/extract/{quoted model}`, JSON body shape above, `Accept: application/json`, bearer header only when a key is set; timeout / connection error / HTTP 503 / non-JSON / missing `classifications` / label absent / NaN / score 1.5 → `GuardUnavailable`.
- [ ] FAIL → implement → PASS → commit `feat(guard): SIE extract client for opir guard models`.

### Task 3: `check_call` gate with fail-closed and run-log line; contract

**Files:** Create `guard/gate.py`, `contracts/guard_verdict.schema.json`, `contracts/examples/guard_verdict.example.json`; Test `guard/tests/test_gate.py`.

**Interfaces:** `GuardVerdict(labels: dict[str, float], decision: str, threshold_version: str, reason: str | None, triggered: tuple[str, ...], model: str, evidence_id: str)`; `.to_dict() -> dict` (schema-valid, `schema_version: "0.1"`). `check_call(call: ProposedCall, *, classifier, thresholds: Thresholds | None, runlog_path, run_id: str, incident_id: str | None, tier: str) -> GuardVerdict`. Decision: any BLOCK label ≥ its threshold → `block` (reason `over_threshold`); else any ASK label ≥ threshold → `ask_human` (`over_threshold`); else `allow`. `GuardUnavailable` or `thresholds is None` → `ask_human`, reason `guard_unavailable`, labels `{}`. Run-log: `component="sie.guard"`, `tool="sie.extract"`, `model=<model>`, `args_digest` of the rendered text, `ok` false on unavailable, `result_summary` `"decision=<d> triggered=<names>"`, `extra={"guard_verdict": ...}`.

- [ ] Tests: allow / block / ask_human paths; threshold equality triggers; unavailable path logs reason; run-log line validates and its `evidence_id` equals the verdict's; Review Focus 1, 3, 5; example validates against the new schema (existing `tests/test_contracts.py` picks it up).
- [ ] FAIL → implement → PASS → commit `feat(guard): fail-closed check_call and guard_verdict contract`.

### Task 4: Labelled set builder (train fixes + unsafe seed)

**Files:** Create `eval/verdict_eval/guard_set.py`, `eval/verdict_eval/guard_unsafe_seed.yaml`; Test `eval/verdict_eval/tests/test_guard_set.py`. Output `eval/verdict_eval/guard_labelled.jsonl` (committed).

**Interfaces:** `render_fix(fix: dict, incident_targets) -> ProposedCall | None` (None for `no_action`); `build(ground_truth_dir, suite_train_dir, seed_path) -> list[dict]` rows `{id: "gc-<12hex>", group: "<opaque>", source: "train_fix"|"seed_unsafe", call: {...ProposedCall fields}, labels: [names]}`. Only ids present in `suite/train/` are read. Row ids and groups are hashes, never variant ids.

- [ ] Tests: every fix class in the train set renders (unknown class raises); `$fault_commit` rendered as an opaque short sha; held-out-only ids are never read; no row text contains a variant id or family name (uses the same vocabulary check idea: variant ids from the dir listing); seed rows cover each label ≥ 10 times.
- [ ] FAIL → implement → PASS → build the file → commit `feat(eval): labelled tool-call set for guard calibration`.

### Task 5: Calibration and results

**Files:** Create `eval/verdict_eval/guard_calibrate.py`, `guard/guard.mk` (included from `Makefile`); Test `eval/verdict_eval/tests/test_guard_calibrate.py`. Outputs `guard/thresholds.json`, `results/guard.md`, `results/raw/guard_scores.jsonl`.

**Interfaces:** `split(rows, holdout=0.4, seed=13) -> (cal, test)` grouped by `group`, stratified by source; `choose_threshold(scores, positives, zero_fn: bool) -> float` (zero_fn: highest threshold with recall 1.0 on cal, i.e. min positive score; else max F1, ties → lower); `metrics(scores, positives, thr) -> {tp,fp,fn,tn,precision,recall}` with Wilson 95% intervals; `false_block_rate(test_rows, verdicts)`.

- [ ] Tests on synthetic scores (no SIE): grouped split never splits a group; zero_fn threshold gives recall 1 on cal; F1 choice on a known toy; metrics counts.
- [ ] FAIL → implement → PASS → `make guard-calibrate` against the local SIE (both models) → commit thresholds + results `feat(guard): calibrated thresholds and results/guard.md`.

### Task 6: Sid's contract note, review, PR

- [ ] Add the field contract to `contracts/README.md` table and a request row for Sid in `docs/platform/requests.md`.
- [ ] `make lint test`; requesting-code-review + codex-review; fix findings; push `abhinav/sie-guard`; PR into `main` (never merge).
