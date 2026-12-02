# Handoff: anish/gate (S3), 2026-12-01

Branch `anish/gate` = `origin/anish/verify` (PR #11, P3) + `origin/main` + `origin/anish/agent-core` (PR #30, S0) + S3. Plan: `docs/plans/anish-gate.md`. Overview, rule table and injection results: `docs/gate/README.md`.

## Done
Gate (six checks) behind S0's `agent.gate.check`/`approve` seam; proposal records in `<run_dir>/proposals/`; human approval (terminal + page on 127.0.0.1:8787; pipeline waits for the page when there's no terminal and applies an approved `ask_human`); `verdict-write` MCP server (`.mcp.json`); live blocked-delete case (`docs/examples/blocked-delete/`); screenshot `docs/demo/approval.png`. 1228 unit tests pass; live test `agent/gate/tests/test_blocked_delete_live.py` passes on kind-verdict. Plan, code and adversarial reviews done and fixed (reviewer agents; Codex was over its usage limit both times).

## Left / depends on others
- ADD-13 guard (PR #26) not merged: check 4 returns `guard_unavailable` → every fix is `ask_human` until it lands, so `auto-approve-if-gate-passes` applies nothing. Intended fail-closed behaviour per the spec.
- ADD-06 (merged #23): wired. `verify.signed` comes from `agent/apply.py` `signed_verify`; `fixed` needs it true. Still open: sign proposal records.
- P7 live fix test: the gate reads `<run_dir>/fixtest.json` with `{pass, patch_sha256}`; P7 should write that.
- S2 Skeptic: the page shows `<run_dir>/skeptic.json` (`verdict`, `summary`) when present.
- S0 apply has no resync entry point yet (`verify.resync` exists in P3).
- Codex review of the final code once its limit resets (10:53 PM).
