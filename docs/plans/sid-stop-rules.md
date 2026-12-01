# ADD-07 Agent stop rules: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enforce in code the seven ADD-07 stop rules: "fixed" only from a passing verify; freeze writes after success; wait for verify before declaring; one write per verify cycle; a clock in every turn; ask_human instead of a silent timeout; log every refusal.

**Architecture:** No Tier 1 loop exists in the repo yet (checked on 2026-12-01: not on `main` or on any branch, and `/agent/` is still commented out in CODEOWNERS). So this ships as the standalone package `agent/stop_rules/`. It has a per-incident write gate (a state machine), a clock that renders the per-turn prompt header, a verdict guard that computes `status` from verify results, a gate run-log writer and a small reference loop that wires them together. Tests drive the loop with a scripted mock model. Sid's loop either uses `run_tier1()` directly or calls the gate, clock and guard from its own loop.

**Tech Stack:** Python 3.12, pytest, jsonschema, `verdict_common.runlog` / `verdict_common.ids`.

**Spec:** `/Users/anishmeruva/Downloads/07-agent-stop-rules.md` (ADD-07; summarized in the PR description).

## Global Constraints
- Run-log lines go through `verdict_common.runlog.append_runlog`. Refusals use component `gate` and carry the reason code in `extra.reason` and the rule number in `extra.rule`.
- IDs are opaque `new_id("ev")`. Nothing in a log line, prompt or verdict names a fault.
- Never read `faults/ground_truth/`, `faults/heldout/` or `faults/.runs/`.
- The verdict must validate against `contracts/verdict.schema.json`. The new optional `status` and `verify_evidence_id` fields don't break the contract, so `schema_version` stays 0.1.
- Wrap-up threshold: 80% of `budget_s` or of `turn_budget`, whichever comes first.
- `fixed` requires the latest verify for this incident with `pass: true`, and `durable: true` once the field exists (ADD-02). Signature checking is an injectable hook (ADD-06); unsigned results are accepted until it lands.

## Review Focus
1. Verify result for a **different incident_id**, or one that fails `verify.schema.json`: it must count as not passed. Never `fixed`.
2. A **"not fixed" / "not yet resolved"** claim must not be rejected as a fixed-claim. A "fixed" claim that cites a *failed* verify's evidence id must be rejected.
3. **Unknown tool names** fail closed and count as writes for the gate.
4. **Declaring in the same turn as a write**: the loop must run verify first, then finalize.
5. **Verify fails, then a new cycle**: one more write is allowed (a new cycle), not refused as `incident_resolved`.

---

### Task 1: Contract fields + reason codes + gate log
**Files:** modify `contracts/verdict.schema.json`, `contracts/examples/verdict.example.json`, `contracts/README.md`, `pyproject.toml` (packages + testpaths add `agent`). Create `agent/__init__.py`, `agent/stop_rules/__init__.py`, `agent/stop_rules/reasons.py`, `agent/stop_rules/gatelog.py`, test `agent/stop_rules/tests/test_gatelog.py`.

**Produces:**
- `reasons.py`: `class Reason(StrEnum)` with `INCIDENT_RESOLVED="incident_resolved"` (rule 2), `ONE_CHANGE_PER_VERIFY_CYCLE="one_change_per_verify_cycle"` (rules 3, 4), `WRAP_UP_NO_NEW_CHANGE="wrap_up_no_new_change"` (rule 5), `FIXED_STATUS_WITHOUT_VERIFY="fixed_status_without_verify"` and `FIXED_CLAIM_WITHOUT_VERIFY="fixed_claim_without_verify"` (rule 1), `BUDGET_EXHAUSTED_NO_DECISION="budget_exhausted_no_decision"` (rule 6). `RULE_OF: dict[Reason, int]`.
- `gatelog.py`: `GateLog(path, run_id, incident_id, tier="1")` with `.refusal(reason: Reason, *, tool: str | None, args: Any, summary: str) -> str` (returns evidence_id; writes `component="gate"`, `ok=False`, `extra={"reason", "rule"}`) and `.event(component, *, tool, args, ok, summary, model=None, tokens_in=0, tokens_out=0, latency_ms=0.0, extra=None) -> str`.
- Verdict schema: optional `status` enum `["fixed","fix_applied_unverified","no_fix_applied"]`, optional `verify_evidence_id` (evidence_id or null).

- [ ] Test: `test_refusal_line_validates_and_carries_reason` (line passes `validate_runlog_line`, component `gate`, ok False, extra.reason == "incident_resolved", extra.rule == 2). Test that the example verdict with `status` still validates (existing `tests/test_contracts.py`).
- [ ] Run → FAIL; implement; run → PASS; commit `feat(agent): stop-rule reason codes, gate run-log, verdict status field`.

### Task 2: Write gate (rules 2, 3, 4, 5)
**Files:** create `agent/stop_rules/gate.py`, test `agent/stop_rules/tests/test_gate.py`.

**Consumes:** `Reason`, `GateLog`.
**Produces:**
- `VerifyRecord(result: Mapping, evidence_id: str)` with `.passed -> bool` (pass is True, durable not False, incident matches, schema valid, signature hook ok).
- `load_verify_result(raw: Mapping, incident_id: str, signature_ok: Callable[[Mapping], bool] | None) -> bool` (the pass predicate).
- `GateDecision(allowed: bool, reason: Reason | None)`, `.as_tool_result() -> {"refused": reason}`.
- `StopRuleGate(incident_id, write_tools: frozenset[str], read_tools: frozenset[str], log: GateLog)` with state `investigating | awaiting_verify | resolved`. Methods `check(tool, args, *, wrap_up: bool) -> GateDecision` (logs refusals), `record_write()`, `record_verify(rec: VerifyRecord)`, properties `awaiting_verify`, `resolved`, `writes_applied`, `last_verify`. Tools in neither set count as writes.

- [ ] Tests: second write after a passing verify → `incident_resolved` and logged. Reads still allowed after resolve. Second write before verify → `one_change_per_verify_cycle`. After a failed verify one new write is allowed. A write while `wrap_up` and no write in flight → `wrap_up_no_new_change`. An unknown tool counts as a write. Verify for another incident / invalid schema / `durable: false` → not passed.
- [ ] RED → GREEN → commit `feat(agent): stop-rule write gate`.

### Task 3: Clock + per-turn header (rule 5)
**Files:** create `agent/stop_rules/clock.py`, test `test_clock.py`.

**Produces:** `Clock(budget_s: float, turn_budget: int, now: Callable[[], float] = time.monotonic)`, `.tick_turn()`, `.snapshot(last_verify: VerifyRecord | None) -> ClockSnapshot(elapsed_s, budget_s, turns_used, turn_budget, last_verify_status: str, last_verify_age_s: float | None, wrap_up: bool, exhausted: bool)`. `WRAP_UP_FRACTION = 0.8`. `render_turn_header(snap, gate_state: str) -> str` contains literal `elapsed_s=`, `budget_s=`, `turns_used=` as `N/M`, `last_verify=` with `age_s=`, plus the wrap-up instruction when `wrap_up`.

- [ ] Tests: the wrap-up flag at 80% of time and at 80% of turns; `exhausted` at 100%; the header contains all fields and the wrap-up line only when due; verify age is computed from the record's capture time.
- [ ] RED → GREEN → commit.

### Task 4: Verdict guard (rule 1)
**Files:** create `agent/stop_rules/verdict_guard.py`, test `test_verdict_guard.py`.

**Produces:** `finalize_verdict(draft: Mapping, *, gate: StopRuleGate, log: GateLog) -> dict`. Code computes `status`: `fixed` iff `gate.last_verify` passed, else `fix_applied_unverified` if `gate.writes_applied > 0`, else `no_fix_applied`. If the draft said `fixed` and code disagrees, log `fixed_status_without_verify`. Drop each claim matching `FIXED_CLAIM_RE` (fixed|resolved|recovered|remediated, not preceded by "not"/"not yet") that doesn't cite the passing verify's evidence id, and log `fixed_claim_without_verify`. Set `verify_evidence_id`. Returns a new dict, validated against the verdict schema.

- [ ] Tests: the model claims fixed before verify → `fix_applied_unverified` plus a logged refusal. A fixed claim citing a failed verify's id is dropped. A fixed claim citing the passing verify is kept. A "not yet fixed" claim is kept.
- [ ] RED → GREEN → commit.

### Task 5: Reference loop (rules 3, 6, wiring) + prompt
**Files:** create `agent/stop_rules/loop.py`, `agent/stop_rules/PROMPT.md`, `agent/stop_rules/README.md`, test `test_loop.py` (mock model).

**Produces:** `ToolCall(name, args)`, `ModelTurn(tool_calls: list[ToolCall], cause_set: list[dict] | None = None, declare: dict | None = None, model: str | None = None, tokens_in=0, tokens_out=0)`. `Model` protocol `turn(system: str, user: str) -> ModelTurn`. `LoopConfig(budget_s, turn_budget, coverage_level=0.9, write_tools, read_tools)`. `run_tier1(*, model, tools: Mapping[str, Callable[[dict], Any]], verify_fn: Callable[[str], Mapping], incident_id, run_id, runlog_path, config, system_prompt: str, now=time.monotonic, signature_ok=None) -> dict` (the final verdict). Per turn: check exhaustion → never-declare; build the prompt (system + header + last results); call the model; process tool calls through the gate (a write marks `awaiting_verify`); at the end of the turn, or before a declare, run verify (blocking) if awaiting; on a declare, `finalize_verdict`. Never-declare: `decision="ask_human"`, the latest cause set, a claim citing the `budget_exhausted_no_decision` evidence id.

- [ ] Tests (the spec's five): a fixed claim before verify; a second write after a pass; two writes in one cycle; budget exhaustion → `ask_human` with the cause set; clock fields in every turn's prompt. Plus: a declare in the same turn as a write runs verify first; the final verdict validates against the schema.
- [ ] RED → GREEN → commit. PROMPT.md is the Tier 1 system-prompt section (stop rules + how the clock and verify results appear).

### Task 6: Review, PR
- [ ] `make test`, `make lint`; independent review (code-reviewer subagent + `codex-review:code`); fix; push `sid/stop-rules`; open the PR into `main` with the prompt diff and reason codes.
- Live train-fault run: **blocked** (no Tier 1 loop or model client, and `verify/` and `faults/` aren't on `main`). Listed as an open item in the PR.

## As built (deviations from the plan)
- The review added `verdict_guard.escalation_verdict` (the public rule 6 hand-off) and reason `model_error_no_decision`. A failed model call hands off instead of crashing.
- `VerifyRecord.from_result(..., not_before=gate.last_write_at)`: a verify must start after the write it follows.
- While verify is unavailable, an `ask_human` declaration is accepted.
- Codex second-model review: not run. The CLI hit its usage limit on 2026-12-01. Re-run `codex-review:code` before merge.
