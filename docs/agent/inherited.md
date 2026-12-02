# What S0 inherited (2026-12-01)

Anish took over Sid's part (agent, safety, story). Surveyed with `git fetch --all` and `gh pr list --state all`. Nothing was merged into `main` under `agent/`.

| Source | What it is | Kept / dropped | Why |
|---|---|---|---|
| `sid/stop-rules` (PR #16, open) | `agent/stop_rules/`: ADD-07 stop rules (verify-before-declare, freeze after success, one change per verify cycle, clock, never-declare guard, logged refusals), reference Tier 1 loop, `status` + `verify_evidence_id` on the verdict | **Kept, not merged here.** Contract fields adopted in verdict v1.0 (`verify_evidence_id`; `status` folded into `decision`, see below). The package rebases onto `anish/agent-core` and S2 wires it into `agent/tier1/`, S3 its gate rules into `agent/gate/`. | The rules are reviewed (Codex round 1) and enforced in code, which is what we want. Merging it here would drag 2.3k lines tied to schema 0.1 into the skeleton before S2 decides the loop shape. |
| `sid/postmortem` (PR #20, open) | `postmortem/`: postmortem + merged timeline, citations, `human_evidence` input, draft `postmortem.schema.json` | **Kept for S4.** `human_evidence` adopted as an optional verdict field. | Separate package with its own tests. S4 builds the report on it. |
| `abhinav/sie-guard` (PR #26, open) | `guard/`: SIE policy guard for write calls, `guard.schema.json` | **Kept for S3.** Verdict v1.0 has an optional `guard_verdict` (its `decision`/`reason`/`evidence_id`). | Abhinav owns the guard. The gate (S3) calls `guard.gate.check_call`. |
| `abhinav/messy-input` (local only) | `evidence/human/`: human_evidence pipeline, draft schema | Not touched. | Abhinav's, not pushed. |
| `anish/eval` (PR #6) `claude_route.py`, `docs/eval/sut-contract.md` | Reference `claude -p` route (command, env, stream parsing, failure classification), SUT contract | **Reused.** `agent/llm.py` copies the command/env/stream/failure logic. Exit 75 and `USAGE_LIMIT:` follow the SUT contract. | One route for the agent and the baseline, as decided Dec 1. |
| `integration/` (merged) mock agent, draft `evidence.schema.json` | Mock Tier 0 OOM agent, evidence draft | **Kept.** The evidence draft is promoted to `contracts/evidence.schema.json` v1.0 (plus `decide` scores). The mock agent now writes verdict v1.0. | The mock is how `make e2e` runs before the real agent works. |
| Sid's `agent/__init__.py` (on PR #16) | Empty package marker | Superseded by this branch's `agent/__init__.py`. | Trivial conflict on rebase: take ours. |

## Verdict `status` → `decision`

Sid's `status` (`fixed` / `fix_applied_unverified` / `no_fix_applied`) and the old `decision` (`proceed` / `ask_human` / `no_action`) become one `decision` enum in v1.0: `fixed | fix_applied_unverified | ask_human | no_action | blocked`. The rule is unchanged: code sets `fixed` only when the passing verify's evidence id is in `verify_evidence_id`. The schema enforces that with `if`/`then`. `stop_rules/verdict_guard.py` needs a small update on rebase (write `decision` instead of `status`).
