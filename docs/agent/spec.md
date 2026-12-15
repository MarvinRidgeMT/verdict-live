# Agent build spec (S1–S4 build against this)

Pattern: a fixed workflow in code, with one bounded Claude investigation loop (Tier 1). See [design.md](design.md). Owner: Anish. Human exception owner during a run: whoever holds the approval page (interactive policy). In eval, nobody: `ask_human` ends the run.

## Trigger and inputs

| Input | Source | Required | Missing / invalid → |
|---|---|---|---|
| `--incident <path>` | `runs/<incident_id>/incident.json` (P4), `contracts/incident.schema.json` | yes | exit 3, `verdict.json` with `decision: ask_human`, `error` set (incident_id from the file if readable, else from `$INCIDENT_ID`, else a fresh `inc-` id) |
| `--run-dir <dir>` | eval / e2e (`runs/<run_id>/`) | yes | usage error, exit 64 |
| `--config <file>` | default `agent/config.yaml`; tests only | no | — |
| `--approval-policy` | `interactive` \| `auto-approve-if-gate-passes` \| `deny-all` | yes | usage error, exit 64 |
| `--sie on\|off` | default `config.sie`, overridden by `$VERDICT_SIE` | no | — |
| `evidence.json` | `<run-dir>/evidence.json`, else `$VERDICT_EVIDENCE_CMD` (placeholders `{incident} {run_dir}`), else the mock (`integration.mocks.evidence`) | yes, after load | `ask_human`, exit 2 |
| env | `RUN_ID` (else derived from run-dir name if it is a `run-` id, else new), `VERDICT_RUNLOG` (else `<run-dir>/runlog.jsonl`), `VERDICT_MCP_CONFIG`, `VERDICT_BUDGET_WALL_S`, `VERDICT_BUDGET_USD`, `VERDICT_MODEL_ROUTE`, `KUBECONFIG` (patcher) | no | config defaults |

The agent never reads `eval/`, `results/`, `faults/` (except the public label list `faults/causes.yaml`), or any `runs/` folder other than its own run-dir and its incident's folder.

## Stage contracts (Python, `agent/types.py`)

```python
route.route(incident, evidence, *, config, sie_on, run_log, memory=None) -> RouteDecision
  # tier "0"|"1", rule, cause_label, sie_class, sie_score, threshold, memory_hit, evidence_ids, reasons
tier0.run(decision, incident, evidence, *, config, run_log, repo_root) -> Tier0Result
  # status "proposal"|"step_down", proposal: Proposal|None, step_down_reason
tier1.run(incident, evidence, route_decision, *, config, run_log, llm, repo_root) -> Tier1Result
  # cause_set: list[Cause], coverage_level, proposal: Proposal|None, frontier usage, ask_human_reason,
  # coverage_interval (5-95% range, real calibration only) and n_calibration
gate.check(proposal, incident, *, config, run_log, sie_on) -> GateResult
  # decision "allow"|"block"|"ask_human", reasons, evidence_id, guard_verdict|None
gate.approve(proposal, gate_result, *, policy, run_log, prompt=input) -> Approval
apply.apply_and_check(proposal, incident, *, config, run_dir, incident_dir, run_log) -> ApplyResult
report.write(verdict, *, run_dir, run_log) -> Path
```

`Proposal`: `diff` (unified diff against `platform/manifests/`), `rationale`, `evidence_ids`, `cause_label`, `target {kind,name,namespace}`, `verify_contract`, `revert_sha | None`.
`Cause`: `cause_label` (from `faults/causes.yaml`), `target {kind,name,namespace} | None`, `score` in [0,1], `evidence_ids`.

Every stage logs through `run_log` (`agent.runlog.RunLogger`) and gets back an `ev-` id. A stage that states a fact returns that id in its result.

## Tools

| Tool | Who | Effect | Authority | Error handling |
|---|---|---|---|---|
| `verdict-read` MCP (P4, `.mcp.json`) | Tier 1 Claude | read only (pods, events, logs, metrics, traces, manifests at HEAD) | `verdict-reader` SA | MCP `isError` is a failed read, logged with `ok: false`. Claude sees the error and continues within budget. |
| `llm.run_claude` | Tier 1, Skeptic, fix drafting, S4 summary | none on the cluster | Max-plan OAuth (`CLAUDE_CODE_OAUTH_TOKEN`), never an API key | usage/rate limit → backoff `retry.backoff_s`, then `UsageLimitError`. Other model errors → `LlmResult(ok=False, error=…)`. |
| `verify apply-and-check` (P3) | `apply.py` only | Git commit + apply as `verdict-patcher` + verify + auto-revert | patcher SA (patch/update only; no delete/create/exec/secrets) | non-zero exit / missing `apply.json` → `fix_applied_unverified` if `applied` is true in `apply.json`, else `ask_human`. Never blindly retried. |
| `guard.gate.check_call` (Abhinav) | gate (S3) | none | — | unavailable → fails closed (`ask_human`) |

Claude gets no write tool. Writes happen only in `apply.py`, after gate + approval, and only for the exact approved `diff`. The approval records `patch_sha256`, and apply refuses a patch whose hash differs.

## Bounds (enforced in code, not the prompt)

| Bound | Config key | Enforced by |
|---|---|---|
| Tier 1 turns | `max_turns.tier1_investigate` (12), `skeptic` (4), `fix` (6) | `claude --max-turns` |
| Tier 1 wall clock | `budget.tier1_seconds` (420) | `llm.py` kills the process group at the deadline |
| Tier 1 list-price spend | `min(budget.tier1_list_usd (1.50), $VERDICT_BUDGET_USD)` | `llm.py` stops the stream when running cost crosses the cap |
| Whole run | `$VERDICT_BUDGET_WALL_S` | the eval kills the process group. The pipeline also checks remaining time before Tier 1 and before apply. |
| Model retry | `retry.max_attempts` (4), `retry.backoff_s` ([5, 20, 60]) | `llm.py` |

## Outputs (receipts)

- `<run-dir>/verdict.json`: `contracts/verdict.schema.json` v1.0. It is **always written**, also on crash paths (top-level `try` in `__main__`).
- `<run-dir>/runlog.jsonl`: `contracts/runlog.schema.json`. One line per stage, model call, tool call and refusal.
- `<run-dir>/report.md` (S4: cited report; S0: minimal).
- `runs/<incident_id>/apply.json`, written by P3, not the agent. It is the receipt the decision is computed from.

## Endings

| Ending | `decision` | Exit |
|---|---|---|
| verify passed (from `apply.json`, verify evidence id logged) | `fixed` | 0 |
| fix applied, verify failed/missing/unsigned; P3 reverted or not | `fix_applied_unverified` | 0 |
| benign / nothing to change | `no_action` | 0 |
| gate blocked the proposal | `blocked` | 0 |
| no confident cause, approval denied/pending, Tier 1 budget exhausted, evidence missing | `ask_human` | 2 |
| unexpected exception, bad incident, contract violation | `ask_human` + `error` | 3 |
| plan usage / rate limit after retries | `ask_human` + `error: "USAGE_LIMIT…"` | 75 |

## Acceptance cases (S0 checks the skeleton; each later prompt adds its own)

| Case | Input | Expected observable result | Checker |
|---|---|---|---|
| normal, stubs | each fixture incident + evidence, policy `auto-approve-if-gate-passes` | valid `verdict.json` (tier "1", cause set from FakeLlm), valid run log, exit per decision | `agent/tests/test_pipeline_e2e.py` |
| missing evidence | no `evidence.json`, no command, mock disabled | `ask_human`, exit 2, run-log line `evidence` ok=false | unit |
| deny-all | fixture + `deny-all` | `ask_human`, approval `approved: false`, no apply call | unit |
| gate block | stub gate returns block | `blocked`, no apply call, `gate` line ok=false `BLOCKED:` | unit |
| usage limit | limit on every attempt | `RETRY usage_limit` lines, then one `USAGE_LIMIT:` line, exit 75 | unit |
| limit then success | limit twice, then ok | no `USAGE_LIMIT:` line, result ok | unit |
| crash | pipeline raises | `verdict.json` still written, `error` set, exit 3 | unit |
| live | tiny `claude -p` prompt | `ok`, tokens > 0, `apiKeySource == "none"`, run-log line valid | `@pytest.mark.live` |
