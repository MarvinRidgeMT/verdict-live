# Handoff: anish/agent-core (S0), 2026-12-01

Stopped early: the session hit its usage limit.

## Done (committed)
- docs/agent/{design,spec,inherited}.md, docs/plans/anish-agent-core.md. The plan was reviewed by a Claude reviewer because Codex was at its usage limit; the revisions are listed in the plan.
- Contracts v1.0 (all five) and README. `integration/` mock agent and readers moved to v1.0. Requests to Abhinav and P5 are in docs/platform/requests.md. `make test` was green (361 passed).
- agent/config.yaml (the shared config the baseline must load), config.py, types.py (S1's interface incl. Proposal.action, RouteDecision.target, Tier0Result.evidence_ids), runlog.py, and llm.py: LlmClient, FakeLlm, UsageLimitError, stream parsing, per-call and reconciliation logging, retry with RETRY lines, cost cap, timeout. LLM fixtures are in agent/tests/fixtures/llm.
- Only a smoke check has run on llm.py (FakeLlm: retry then success; limit raised after 4; auth failure). **There are no pytest files for agent/ yet.**

## Left (plan Tasks 2-6)
1. agent/tests: test_config, test_runlog, test_llm (fixtures exist), a static ground-truth guard, and a check that pyproject has `agent` in wheel packages + pytest testpaths (S1 adds it too).
2. evidence.py, route.py stub (tier 1), tier0 stub (step_down), tier1 stub (one llm call with json_schema), gate stub + approval policies, apply.py (integration template; stub when `verify` is missing; resync/revert "not wired"), report stub.
3. pipeline.py + __main__.py: always write verdict.json; exit 0/2/3/75/64; `--config` for tests; fake `claude` script in agent/tests/fixtures/fake_claude.py; 3 fixture incidents; subprocess E2E test.
4. Live test (`@pytest.mark.live`). The sandboxed shell can't reach the keychain login ("Not logged in"): run it outside the sandbox, or with CLAUDE_CODE_OAUTH_TOKEN set.
5. Review (requesting-code-review + codex-review:code after 5:49 PM), then push and open a PR. Message S1 (session "S1 tier-0 playbooks") when it's pushed, and tell P5/P11 that VERDICT_AGENT_CMD = `uv run python -m agent --incident {incident} --run-dir {run_dir} --approval-policy {approval_policy}` and that the shared config is agent/config.yaml.
