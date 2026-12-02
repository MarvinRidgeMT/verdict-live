# S0 Agent skeleton, final contracts, entry point: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (the spec is pre-approved by Anish). Steps use `- [ ]` tracking. TDD: failing test first for every module.

**Goal:** `python -m agent` runs incident → evidence → route → tier0|tier1 → gate → approval → apply → verify → report end to end, with stubs where S1–S4 plug in. It always writes a schema-valid `verdict.json` and run log. Contracts are final at v1.0, and there is one real `claude -p` client.

**Architecture:** see `docs/agent/design.md` (module map, code/small model/Claude table, deviations) and `docs/agent/spec.md` (stage contracts, bounds, endings).

**Spec:** `S0-agent-skeleton.md` (Anish, Dec 1). Branch `anish/agent-core`; PR into `main`; never merge.

## Global constraints
- Repo rules (`CLAUDE.md`): no cluster changes in this prompt (nothing here touches the cluster; the live test only calls `claude -p`); opaque ids; never read `faults/ground_truth`, `faults/heldout`, `faults/.runs`.
- Repo formats win over the spec sample where they differ (`ev-<12 hex>`, run-log field names): design.md, Decisions 1–2.
- Contract changes stay inside `contracts/`, `verdict_common/runlog.py` (version constant), and the callers on `main` that write those versions (`integration/mocks/*`, `audit/tests`). Open branches update on rebase. The migration note goes in `contracts/README.md`.

## Task 1: contracts v1.0
Files: `contracts/{incident,evidence,verdict,runlog,verify}.schema.json`, `contracts/examples/*.example.json`, `contracts/README.md`, `tests/test_contracts.py`, `verdict_common/runlog.py`, `verdict_common/tests/test_runlog.py`.
- [ ] Tests first: every schema says `v1.0` in `$comment` (no DRAFT), `schema_version` is `"1.0"` in every example; evidence is now in the expected set; verdict rules: `fixed` needs `verify.pass == true` + `verify_evidence_id` + a fix + approved; non-`fixed` must not carry `verify_evidence_id`; `fix_applied_unverified` needs a fix; runlog accepts optional `prev_hash`/`hash`; verify accepts optional `durable`/`scope_ok`/`signature`; 0.1 docs of incident/runlog/verify still validate (no breaking change there); verdict 0.1 does not.
- [ ] verdict v1.0 (breaking): required `schema_version, incident_id, run_id, tier, decision, cause_set[{cause_label, target, score, evidence_ids}], coverage_level, fix, gate, approval, verify, claims, frontier_tokens, cost_usd_list_equiv, time_to_healthy_s, evidence_ids`; decision enum `fixed|fix_applied_unverified|ask_human|no_action|blocked`; optional `verify_evidence_id`, `outcome {applied, claimed_fixed, commit}` (P5 request), `route`, `human_evidence {path, evidence_ids}`, `error`; `gate.guard_verdict` optional.
- [ ] evidence v1.0: promote `integration/schemas/evidence.schema.json`, tighten ids (`inc-`, `run-`, `ev-`), add optional `decide {model, scores[{cause_label, score}], evidence_id} | null` and `sie: on|off`.
- [ ] runlog/incident/verify: `schema_version` enum `["1.0", "0.1"]` (0.1 accepted until Dec 6, documented); runlog optional `prev_hash`/`hash` (ADD-06); verify optional `durable`, `scope_ok` (ADD-02), `doc_type`, `signature` (ADD-06).
- [ ] `verdict_common.runlog.SCHEMA_VERSION = "1.0"`.
- [ ] Update `integration/mocks/{agent,evidence}.py` (verdict v1.0: `proceed` → computed decision, `cause` → `cause_label`; evidence 1.0), `integration/{crossref,facts,e2e}.py` readers (`cause_label`), their tests, `audit/tests/test_noop_probe.py`.
- [ ] `make test` green. Commit `feat(contracts): v1.0`.
- [ ] Note to Abhinav in `docs/platform/requests.md` (evidence v1.0 fields, `decide` block); note to P5 (`cause_label`, `decision` enum, exit 2, `outcome`).

## Task 2: agent package core (config, types, runlog)
Files: `agent/__init__.py`, `agent/config.yaml`, `agent/config.py`, `agent/types.py`, `agent/runlog.py`, tests.
- [ ] `config.yaml` with the spec defaults plus `model_route`, `prices` (Opus 5.5: input 4, output 20, cache_write 5 (5m), cache_read 0.20; source URL), `effort: high`, `apply`, `evidence`.
- [ ] `load_config(path=None, overrides=None)`; `price_table(cfg)` (eval config prices when present and non-null, else ours); `cost_usd(cfg, model, usage)`.
- [ ] `RunLogger(path, run_id, incident_id)`: `.log(...) -> evidence_id` (validated via `append_runlog`).
- [ ] pyproject: add `agent` to wheel packages and pytest testpaths.

## Task 3: `agent/llm.py`
- [ ] Tests with `FakeLlm` + recorded stream fixtures: per-response run-log lines deduped by message id, reconciliation line, cache tokens in `extra`, `extra.route`, cost = list-price equivalent, `structured_output` parsed into `json`, usage-limit retries then `UsageLimitError` (sleep injectable), auth failure → `LlmResult(ok=False)`, `apiKeySource != "none"` → error.
- [ ] `run_claude(prompt, system, allowed_tools, mcp_config, max_turns, json_schema=None, *, component, run_log, config, timeout_s=None, budget_usd=None) -> LlmResult`: builds the `claude -p` command (as `claude_route.build_command`), env (as `child_env`, OAuth only, API keys stripped), runs from an empty temp dir, reads stream-json lines, enforces wall clock and list-price cap, classifies failures.
- [ ] `LlmResult` fields per the S0 spec.

## Task 4: evidence, stubs, apply, report
- [ ] `agent/evidence.py`: `load_evidence(incident_path, run_dir, *, config, sie_on, run_log)`: file → `$VERDICT_EVIDENCE_CMD` → mock (if `evidence.allow_mock`); validates against the contract; logs `evidence` line.
- [ ] `agent/route.py` (stub → tier "1"), `agent/tier0/__init__.py` (stub → step_down), `agent/tier1/__init__.py` (one `llm.run_claude` call returning a cause set via `json_schema`), `agent/gate/__init__.py` (stub allow + real approval policies), `agent/apply.py` (P3 template via `integration.config`; stub result when `verify` isn't installed), `agent/report/__init__.py` (minimal report.md).

## Task 5: pipeline + CLI
- [ ] `agent/pipeline.py`: `run(args, *, llm=None, apply_fn=None, clock=…) -> PipelineOutcome`; decision computed from receipts; verdict assembled + validated against the contract before writing.
- [ ] `agent/__main__.py`: argparse, top-level guard that always writes `verdict.json`, exit codes 0/2/3/75.
- [ ] Fixtures: 3 incidents + evidence + recorded FakeLlm responses; subprocess E2E test (`python -m agent`) with `AGENT_FAKE_LLM=<fixture>` env hook (test-only; refused unless the path is under `agent/tests/fixtures`).
- [ ] Defaults: `integration/config.yaml` agent `real.cmd` already matches; add `--sie` note. `VERDICT_AGENT_CMD` default documented.

## Task 6: live test, review, PR
- [ ] `agent/tests/test_llm_live.py` `@pytest.mark.live`: tiny prompt; run it and show output.
- [ ] Full `make test` + ruff; code review (superpowers:requesting-code-review, codex-review:code); fix; push; PR; tell S1/S2, P5, P11.

## Revisions after the independent plan review (round 1, Claude reviewer: Codex was at its usage limit)
- Eval interop: exact patch for `anish/eval` filed as a tracked request: `cause_label`, exit 2 = normal finish, map `fixed`/`fix_applied_unverified` → `proceed` in the scorer, stubs write v1.0, sut-contract §1.3 updated.
- `USAGE_LIMIT:` only on the final give-up; retries log `RETRY usage_limit`.
- No reads of `eval/`: prices and model settings live only in `agent/config.yaml`.
- Mock agent: apply first, then compute the decision from `apply.json`, then write the verdict. `integrate.py` reads `const` or `enum` schema versions. The draft evidence schema is moved, not copied.
- Fake `claude` binary via `--config` instead of an env hook. `KUBECONFIG` for `claude -p` = reader or none. Absolute MCP path. Static ground-truth test. Argparse exits 64.
- Not adopted: "cache read should be $0.40". The pricing page row for Opus 5.5 is $4 / $20 / $5 / $8 / $0.20 (input, output, 5m write, 1h write, cache read).
