# Agent design (S0, owner Anish)

The agent is a **fixed workflow in code**. A bounded Claude loop sits inside exactly one stage (Tier 1 investigation), plus two short Claude calls (Skeptic and fix drafting). Code chooses every transition. A model never decides whether a change is applied, approved or "fixed".

## Data flow

```
python -m agent --incident runs/<inc>/incident.json --run-dir runs/<run> --approval-policy P [--sie on|off]
  │
  ├─ load + validate incident.json ──────────────────────────────┐ (contracts/incident.schema.json)
  ├─ evidence.py: <run-dir>/evidence.json │ $VERDICT_EVIDENCE_CMD │ mock   (contracts/evidence.schema.json)
  ├─ route.py: rules → memory → Decide score ≥ routing.tier0_min_class_score ?
  │      ├─ tier "0" → tier0.run()  → Proposal | step_down ─┐
  │      └─ tier "1" ← (or step_down) ───────────────────────┤
  │                  tier1.run(): Claude investigates via verdict-read MCP,
  │                  returns cause SET + fix proposal (llm.py is the only Claude caller)
  ├─ gate.check(proposal)  → allow | block | ask_human       (deterministic rules + SIE guard)
  ├─ approval(policy)      → approved | denied | pending
  ├─ apply.apply_and_check(patch) → `verify apply-and-check` (P3): Git commit, apply as
  │      verdict-patcher, verify contract, auto-revert on failure → runs/<inc>/apply.json
  ├─ decision from verify result (code, never the model):
  │      fixed | fix_applied_unverified | ask_human | no_action | blocked
  └─ report: <run-dir>/verdict.json (+ report.md); a run-log line for every step
```

Every stage appends run-log lines to `<run-dir>/runlog.jsonl` through `agent.runlog.RunLogger`. Each line has an `ev-<12 hex>` id. `verdict.json` and the report cite those ids, so every claim traces back to a logged fact.

## Module map

| Module | Owner prompt | Status after S0 |
|---|---|---|
| `agent/__main__.py` | S0 | CLI, exit codes, always writes `verdict.json` |
| `agent/pipeline.py` | S0 | Real orchestration, with stubs at the S1–S4 seams |
| `agent/config.py`, `agent/config.yaml` | S0 | Model, turns, budgets, routing, retry, prices. **The P5 baseline imports this file.** |
| `agent/types.py` | S0 | Frozen dataclasses shared across stages (RouteDecision, Tier0Result, Proposal, CauseSet, GateResult, Approval, ApplyResult) |
| `agent/runlog.py` | S0 | `RunLogger`: run/incident ids filled in, returns the evidence id |
| `agent/llm.py` | S0 | **The only place Claude is called.** `run_claude(...) -> LlmResult`, `FakeLlm`, `UsageLimitError` |
| `agent/evidence.py` | S0 | Load / produce / mock `evidence.json` |
| `agent/route.py` | S1 | Stub: always Tier 1 |
| `agent/tier0/` | S1 | Stub: `step_down` "no playbook" |
| `agent/tier1/` | S2 | Stub: one `llm` call (FakeLlm in tests) that returns a fixed cause set |
| `agent/gate/` | S3 | Stub gate (allow) + real approval policies |
| `agent/apply.py` | S0 | Calls P3 `verify apply-and-check` (template from `integration/config.yaml`, or `VERDICT_VERIFY_APPLY_CMD`), else a stub result |
| `agent/report/` | S4 | Minimal `report.md` |

## Step-by-step: code, small model, or Claude

Superlinked's rule: use the agent only for what varies. Every row that can be decided by rules is code.

| Step | Who | Why |
|---|---|---|
| Parse and validate the incident | Code | Fixed schema. |
| Evidence extraction (`evidence.json`) | Small model (SIE, Abhinav) / code fallback when `--sie off` | Bounded extraction from logs and events. No frontier tokens. |
| Route Tier 0 vs Tier 1 | Code over small-model scores | Rules first, then incident memory, then Decide's class score against a calibrated threshold. A fixed threshold is auditable; a model router would not be. |
| Tier 0 playbook | Code | Known failure, known fix (e.g. OOMKilled → raise the limit). Zero frontier tokens is the point of the tier. |
| **Tier 1 investigation** | **Claude (bounded loop)** | The next useful read depends on what the last one returned (an event names a pod, whose logs name a dependency, whose trace names a NetworkPolicy). That can't be written as fixed branches. Bounds: `max_turns.tier1_investigate`, `budget.tier1_seconds`, `budget.tier1_list_usd`, read-only MCP tools only. |
| **Cause set (coverage)** | **Claude proposes candidates; code calibrates** | Claude ranks candidate labels from `faults/causes.yaml`. Conformal calibration (code, Abhinav's scores) turns them into a set with a coverage level. The guarantee comes from calibration, not from the model. |
| **Skeptic** | **Claude, single call** | One adversarial pass over the top cause, against the same evidence. It catches anchoring on the first plausible story. Short (`max_turns.skeptic`), no tools beyond reads. |
| **Fix drafting (Tier 1)** | **Claude, single call** | Writing a minimal manifest diff for an unfamiliar cause varies per case. Output is a unified diff that code then checks. |
| Safety gate | Code + small model (SIE guard) | Deterministic rules (no delete, no secrets, namespace scope) and the guard's policy scores. Must not be talked out of a refusal, so no frontier model. |
| Approval | Code (policy) or human | `interactive`, `auto-approve-if-gate-passes`, `deny-all`. |
| Apply | Code (`verify apply-and-check`, P3) | Git commit as `verdict-patcher`, with RBAC enforced. |
| Verify and revert | Code (P3) | Independent health checks. The decision `fixed` exists only if verify passed. |
| Report | Code (+ optional Claude summary in S4) | Claims are assembled from run-log facts. The claim checker rejects any sentence without an `[ev-…]` citation. |

## Decisions and deviations from the S0 spec (with reasons)

1. **Evidence ids stay `ev-<12 hex>`**, not `ev_<4+ hex>`. The merged contracts, `verdict_common.ids`, the incident builder, the eval, the postmortem and the guard all use `ev-` with 12 hex. Changing it would break every open branch. The S4 claim checker matches `\[ev-[0-9a-f]{12}\]`. The same applies to `run-` and `inc-` ids.
2. **Run-log field names stay as in the merged schema** (`tokens_in`, `tokens_out`, `tool`, `component`). Cache tokens go in `extra.cache_read_tokens` / `extra.cache_write_tokens` and the route in `extra.route`, matching `docs/eval/sut-contract.md` on `anish/eval`. The spec's sample line (`input_tokens`, `event`) is illustrative only.
3. **`claude -p --output-format stream-json`**, not `json`. The eval contract needs one run-log line per API response, plus a reconciliation line from `modelUsage`. Only the stream carries per-response usage. The final `result` event has the same fields as `--output-format json` (`structured_output`, `usage`, `modelUsage`, `num_turns`, `session_id`, `is_error`). Parsing follows `eval/verdict_eval/claude_route.py` (P5's reference implementation, copied, since that branch isn't merged).
4. **Exit codes:** `0` handled (fixed, fix_applied_unverified, no_action, blocked), `2` asked a human, `3` infrastructure error, plus **`75` on a usage or rate limit**. 75 is what the eval contract (`docs/eval/sut-contract.md` §1.4) already treats as `infra_error`, never scored. The eval currently scores any non-zero exit as `sut_crash`, so P5 must accept `2` as a normal finish (request filed in `docs/platform/requests.md`).
5. **Usage limit:** `llm.py` retries with backoff `retry.backoff_s` up to `retry.max_attempts`. The backoff counts against the Tier 1 deadline. Intermediate attempts log `RETRY usage_limit …` (tokens still counted), because the eval throws away any run whose log has a `USAGE_LIMIT:` line. Only the final give-up raises `UsageLimitError`. The pipeline then logs `result_summary: "USAGE_LIMIT:<epoch?> <msg>"`, writes an `ask_human` verdict and exits 75.
6. **Cost** is the API list-price equivalent, computed from tokens with `agent/config.yaml` `prices` (checked against https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-01: Opus 5.5 input $4, output $20, 5-minute cache write $5, cache read $0.20 per MTok). Claude Code's `total_cost_usd` is never used. The agent never reads `eval/` (SUT contract). `agent/config.yaml` is the single source for model settings and prices, and the eval reads or mirrors it (request to P5).
7. **Model and route (changed 2026-12-02, Anish's Dec 1 eval decision, confirmed by Anish):**
    - Both systems run `claude-sonnet-5-5` on route `api`: `claude -p` billed to the eval API key (`ANTHROPIC_API_KEY` from the harness). `init.apiKeySource` must be `"ANTHROPIC_API_KEY"`.
    - The Max plan stays as the fallback route `plan` (`apiKeySource: "none"`). `$VERDICT_MODEL_ROUTE` picks the route, and `claude_code` is an alias for `plan`.
    - Out of API credit (or a missing key) raises `LlmInfraError`: `ask_human`, exit 3, never 75.
    - This replaces the S0 spec's "Opus 5.5 on the Max plan, never an API key". Prices for both models are in `agent/config.yaml`, which the eval mirrors with a parity test.
8. **Apply command:** `agent/apply.py` reuses `integration/config.yaml`'s `verify_apply` template and `integration.config.render`, so `make e2e`, the mock agent and the real agent run the identical P3 command. When `verify` isn't installed (P3 unmerged), apply returns a stub result marked `stub: true`, and the decision becomes `fix_applied_unverified` only if a real apply ran. Otherwise it is `ask_human`.
9. **`--sie off`** sets `VERDICT_SIE=off`. Evidence then comes from the rules-only fallback (component `fallback.*`), and the router ignores Decide scores.
10. **Credentials and isolation for `claude -p`:**
    - The child env is an allowlist: PATH, HOME, locale, TLS/proxy settings, and `CLAUDE_CODE_OAUTH_TOKEN`. So no API keys, no `FAULT` / `EVAL_*` / `VERDICT_*` values, no stray tokens, and none of a parent Claude Code session's internals: `CLAUDE_CODE_SIMPLE=1` would force bare mode, which refuses OAuth.
    - `KUBECONFIG` is set to the reader kubeconfig (`paths.reader_kubeconfig`) or left out, so Claude and its MCP server never hold patcher rights.
    - `--tools ""` (no Read/Bash), `--restricted`, `--setting-sources ""` and `--strict-mcp-config`.
    - It runs from an empty temp dir, gets a fresh `CLAUDE_CONFIG_DIR` when an OAuth token is set, and `apiKeySource` must be `"none"`.
    - Isolation is always on. `--bare` is not used because it refuses OAuth.
11. **Tests replace the model with a fake `claude` binary**, not a hook in production code. `python -m agent --config <file>` (default `agent/config.yaml`; the eval never passes it) can point `model_route.claude_bin` at `agent/tests/fixtures/fake_claude.py`, which replays a recorded stream-json transcript. This also exercises the real stream parser. In-process unit tests inject `FakeLlm`.
12. **Labels:** Tier 1 ranks labels from `faults/causes.yaml`, the only file under `faults/` the agent may read: it is the public label list, not ground truth. A request asks P5 to allow it in the SUT contract. A static test asserts `agent/` never mentions `faults/ground_truth`, `faults/heldout` or `faults/.runs`.
13. **Argparse errors exit 64** (EX_USAGE), not 2, so a bad command line can't look like `ask_human`.
14. **Tier 1 spend cap** = `min(budget.tier1_list_usd, $VERDICT_BUDGET_USD)`. `frontier_tokens` counts input + output + cache read + cache write, the same as the eval's `token_cap`.

15. **The gate stub still allows (spec), but it has a deterministic floor.** A patch may only edit existing files under `platform/manifests/<incident namespace>/`. Protected namespaces, new or deleted files and other paths are `BLOCKED:<rule>`. This keeps a model-written patch from becoming an arbitrary write before S3 lands. P3's apply-and-check adds RBAC and its own scope refusal.
16. **Receipts are bound.** `apply.json` counts only if it names this incident and the approved patch's sha256, uses real booleans and the requested contract. An earlier attempt's file is moved aside first. `scope_ok: false` or `durable: false` is never `fixed`. Signatures (ADD-06) are checked once they merge (`verify.signed`).
17. **A verdict always exists.** A provisional `ask_human` verdict is written as soon as the incident is read. Every later write is atomic (`os.replace`) and strict JSON (no NaN). Tier 1 and apply are capped to the run's remaining wall clock.

18. **Time budget inside the eval's 600 s run.**
    - `apply` is 60 s window + 240 s verify timeout + 30 s margin = `wall_s` 330.
    - The pipeline reserves that whole 330 s before Tier 1 starts. A killed apply-and-check leaves the cluster in an unknown state, which is worse than a shorter investigation.
    - So in the eval, Tier 1 gets about 240 s. `tier1_seconds: 420` stays as the cap for longer runs.
    - Asked by P5 (2026-12-01).

19. **`resync` is wired (2026-12-02, for S2's drift fixes).**
    - `apply.py` runs P3's `python -m verify resync --incident <id> --targets Kind/ns/name --as patcher [--contract c]`, or `$VERDICT_VERIFY_RESYNC_CMD` as an override.
    - It reads `runs/<incident>/resync.json` (an earlier one is moved aside first) and binds it: same incident, identity `patcher`, exactly the approved target, the requested contract.
    - A passing resync is `fixed`; a re-applied target that fails verify is `fix_applied_unverified`. Nothing is committed and nothing can be reverted.
    - `revert` is wired too (2026-12-11, X1): see 20.
20. **`revert` is wired (2026-12-11, X1).**
    - `apply.py` applies a revert as the reverse diff of its commit (`agent.gate.revert_diff`, `git diff <sha> <sha>^ -- platform/manifests` in P3's manifests checkout), through the same `verify apply-and-check` as a patch. The gate gated exactly those bytes, so P3 commits it on the run branch, verifies it and reverts it if verify fails.
    - The approval binds `revert_sha` and `base_rev` (`proposal_sha256`); apply.json must carry the sha256 of the reverse diff. A sha that isn't a commit, or a commit that changed nothing under `platform/manifests/`, is refused before anything runs.
    - Tier 1 proposes a revert when the fault lives in the deployed Git (see `docs/agent/tier1.md`, "Drift faults"). Tier 0's `revert_commit` playbook now reaches P3 instead of stopping at "not wired".
    - **`adopt` (Anish approved, P3 PR #43, S3 PR #33)** adds a live-only object to Git.
        - It's applied by apply-and-check as a patch, never a create.
        - The floor allows exactly one new `platform/manifests/<ns>/<kind>-<name>.yaml` plus an edit of that dir's `kustomization.yaml`. S3's gate and P3 judge the content against the live object.
        - The receipt's `adopted_objects` must be exactly `[Kind/ns/name]` of the target, and a plain `patch` must adopt nothing.
21. **`verdict.human_evidence` (ADD-01, 2026-12-15).** When `python -m evidence` wrote `<run-dir>/human_evidence.json` for this incident, the verdict carries `human_evidence: {path: "human_evidence.json", evidence_ids}`: the claims' `evidence_id`s (run-log lines of the run). Claims are untrusted human statements, so the verdict only references them: they never change causes, the fix or the decision. No file, an unreadable one or one for another incident: the field is omitted.

## Live check (`claude -p` on the Max plan)

`RUN_LIVE=1 uv run pytest agent/tests/test_llm_live.py -s` makes two tiny calls at low effort:
1. Auth, structured JSON, and token and cost logging.
2. A sentinel file in the repo that the model must not be able to read.

Claude Code must be signed in on the machine (`claude` then `/login` with the Max account, or `claude setup-token` and export `CLAUDE_CODE_OAUTH_TOKEN`). `claude auth status` must say `loggedIn: true`. A session launched from inside the Claude desktop app is not logged in for `claude -p` on its own. On the pre-registered `api` route the live tests instead need `ANTHROPIC_API_KEY` (the eval key) exported.

## Test layout

- Unit tests sit next to the code (`agent/tests/test_*.py`), with Claude mocked by `FakeLlm` (replays recorded `stream-json` transcripts from `agent/tests/fixtures/llm/`).
- `agent/tests/fixtures/incidents/`: three fixture incidents (OOM, crashloop-like, noisy benign) with evidence. These are generic shapes, not suite variants, and contain no ground truth.
- The pipeline end-to-end test runs `python -m agent` as a subprocess on each fixture and validates `verdict.json` and every run-log line against the contracts.
- `@pytest.mark.live`: one real `claude -p` call with a tiny prompt. It checks auth (`apiKeySource == "none"`), JSON parsing and token logging. It runs only with `RUN_LIVE=1`.
