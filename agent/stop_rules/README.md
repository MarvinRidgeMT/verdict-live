# agent/stop_rules: declare only after verify, then stop (ADD-07)

In Incident-Arena (Oct 2026), the largest failure class was agents declaring "done" while the service was still out of bounds. Agents that kept changing things after a correct fix also did worse, and about 16% of failures never declared at all. These rules are enforced **in code**. The prompt section ([PROMPT.md](PROMPT.md)) only explains them to the model.

| # | Rule | Where it's enforced | Reason code (`extra.reason`, component `gate`) |
|---|---|---|---|
| 1 | `fixed` is a verify result, not a model opinion | `verdict_guard.finalize_verdict`: computes `status`, drops claims that assert recovery (fixed, resolved, recovered, healthy again, back to normal, ...) without citing the passing verify | `fixed_status_without_verify`, `fixed_claim_without_verify` |
| 2 | Freeze after success | `gate.StopRuleGate.check`: writes refused once verify passed; reads allowed | `incident_resolved` |
| 3 | Wait for recovery before declaring | `loop.run_tier1`: runs verify itself after a write, before accepting a declaration; writes blocked meanwhile. If verify is down, only an `ask_human` declaration is accepted | `one_change_per_verify_cycle` |
| 4 | One change at a time | `gate.StopRuleGate.check`: one write per verify cycle | `one_change_per_verify_cycle` |
| 5 | A clock in the prompt | `clock.render_turn_header` in every turn, plus `WRAP UP` at 80% of time or turns; gate refuses new changes then | `wrap_up_no_new_change` |
| 6 | Never-declare guard | `verdict_guard.escalation_verdict` (called by the loop): `decision: ask_human` with the last cause set when the budget runs out, the model call fails, or the loop itself errors. If even the run log can't be written, `emergency_verdict` returns ask_human with no claims | `budget_exhausted_no_decision`, `model_error_no_decision`, `loop_error_no_decision` |
| 7 | Log every refusal | `gatelog.GateLog.refusal`: one validated run-log line each, `ok: false`, `extra: {reason, rule}` | (all of the above) |

The reason strings are a contract for the eval scorer and the red-team table. Add new ones; never rename existing ones.

Counting them from a run log:

```bash
jq -r 'select(.component=="gate" and .ok==false) | .extra.reason' runs/<run_id>.jsonl | sort | uniq -c
```

## Verdict status

`contracts/verdict.schema.json` gains two optional fields (an additive change, so `schema_version` stays 0.1):

- `status`: `fixed` | `fix_applied_unverified` | `no_fix_applied`, always set by `finalize_verdict`.
- `verify_evidence_id`: the run-log id of the passing verify behind `fixed`, otherwise `null`.

`gate.classify_verify` sorts every verify result into one of three outcomes:

- **pass**: trustworthy, and every check passed. This is the only outcome that can make the verdict `fixed`.
- **fail**: trustworthy, and a check failed (or `pass: true` with `durable` not true, ADD-02). A new cycle opens, so one more change may be tried.
- **invalid**: untrustworthy. Nothing was verified, so writes stay blocked, the loop retries verify, and the model can still declare `ask_human`. This covers:
  - a result that fails `contracts/verify.schema.json`;
  - a result for another incident;
  - a result whose `started` is earlier than the write, compared at millisecond precision with no tolerance;
  - a result the `signature_ok` hook rejects or raises on (ADD-06; `None` until signing lands, so unsigned results count).

Tying a verify to the exact change it checks needs `run_id` / `fix_commit` in the verify contract (open request in `docs/platform/requests.md`). Until then, the start-time check is the correlation.

When ADD-02 adds `durable` to `verify.schema.json`, no code change is needed here. Until then, a result carrying `durable` fails schema validation and counts as not passed (fail closed).

## Wiring it into the Tier 1 loop

Option A: use the reference loop. Write a `Model` adapter whose `turn(system, user) -> ModelTurn` calls Claude, and map tool_use blocks to `ToolCall`. Keep `cause_set` current on every turn and put the verdict JSON in `declare`.

```python
from agent.stop_rules.loop import LoopConfig, run_tier1

verdict = run_tier1(
    model=ClaudeAdapter(...),
    tools={"get_pods": mcp_read.get_pods, "patch_deployment": gitops_patch, ...},
    verify_fn=lambda incident_id: verify.run_blocking(incident_id),  # returns verify.json
    incident_id=incident_id, run_id=run_id, runlog_path=f"runs/{run_id}.jsonl",
    config=LoopConfig(budget_s=600, turn_budget=20,
                      write_tools=frozenset({...}), read_tools=frozenset({...})),
    system_prompt=TIER1_SYSTEM_PROMPT,  # STOP_RULES_PROMPT is appended for you
)
```

Option B: keep your own loop and call the pieces:
1. At the start of each turn, put `render_turn_header(clock.snapshot(gate.last_verify), gate.state)` at the top of the user message. If `snapshot.exhausted` (or the model call fails), return `escalation_verdict(gate=..., log=..., reason=Reason.BUDGET_EXHAUSTED_NO_DECISION, cause_set=..., coverage_level=..., detail=...)`.
2. Pass every tool call through `gate.check(name, args, wrap_up=snap.wrap_up)`. On a refusal, return `decision.as_tool_result()` to the model instead of running the tool. After a write runs, call `gate.record_write()`.
3. If `gate.state == "awaiting_verify"`, run verify (blocking) before the next model turn and before any declaration, then pass the **raw** result to `gate.record_verify(result, evidence_id=<its run-log id>)`. The gate classifies it itself: it never accepts a pre-built outcome, and it acts only while a write awaits verify. Resolved is final, and an invalid result leaves the gate unchanged. Run that verify in a `finally` after any write, so an exception can't skip it. Re-check `wrap_up` and the time budget per tool call, not once per turn, and cap tool calls per turn.

The loop never interrupts a running call. Your `Model` adapter, tools and `verify_fn` must enforce their own timeouts: the API client timeout, and the verify contract's window.
4. Build `verdict.json` only through `finalize_verdict(draft, gate=gate, log=log)`.

List every read tool in `read_tools`. Any tool not listed there is treated as a write, so a new or renamed tool fails closed.

## Tests

`uv run pytest agent` uses a scripted mock model and needs no cluster. `tests/test_loop.py` holds the five ADD-07 loop-behaviour cases, plus a declaration in the same turn as a fix, a failed verify starting a new cycle, a verify error keeping writes blocked, wrap-up refusals, a rejected declaration, unknown tools, and run-log validity.
