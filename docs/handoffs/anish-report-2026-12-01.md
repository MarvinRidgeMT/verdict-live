# Handoff: anish/report (S4 cited report), 2026-12-01

Stopped early: usage limit reached.

## State
- Branch `anish/report`, worktree `.claude/worktrees/s4-report-postmortem-097bf9`, based on `origin/sid/postmortem` (PR #20, ADD-08). The user chose this base because `anish/agent-core` doesn't exist and S0–S3 have no commits yet.
- Commits: `da0e8c0` plan (`docs/plans/anish-report.md`), `e7c59bc` claim checker.
- Done: `postmortem/claimcheck.py` + `postmortem/tests/test_claimcheck.py` (Task 2's checker: ids must be in this run's log; numbers, times and dates must be in a cited payload, with display rounding). 123 tests pass and ruff is clean. Not yet wired in: `citations.py` is still what the CLI uses.
- Not pushed. No PR yet.

## Plan review
- Codex was out of usage (until about 5:49 PM on 2026-12-01). A fresh Claude subagent ran an independent plan review in the background; its result is in the session transcript, not here. Re-run `codex-review:plan` on `docs/plans/anish-report.md` before Task 1 if possible, and fold in what it finds.

## Next, in order (see the plan)
1. Task 1: `git mv postmortem report` (+ the contracts schema), rename components `postmortem.*` → `report.*`, add `derive.py` (a `report.derive` run-log line holding computed numbers), the verdict box, Skeptic refutations, `run_id`.
2. Task 2, the rest: `payloads.py` (id → run-log line, the read doc for `report.source`, `derive` values, evidence/human entries), and replace `citations.check` with `claimcheck.check`.
3. Task 3: `pipeline.py` (check → one `report` run-log line per failure → code-only rebuild → `generated_by: code_fallback`), the `report.json` shape, CLI `python -m report --run`, `make report RUN=`, the `claude -p` summary route.
4. Task 4: `resolve_run` for the two-folder live layout, memory (still a stub: Abhinav's API isn't on any branch), the approval-page link (Sid's page isn't on any branch; file a request), the 4 goldens, a live sample via `make e2e AGENT=mock EVIDENCE=mock` then `make report`.
5. Reviews (`requesting-code-review`, `codex-review:code`), push, PR into `main` stacked on #20.

## Missing upstream (to report back)
- `verdict.json` has no Skeptic/refuted or routing fields (`additionalProperties: false`). The plan reads them from run-log lines with a `skeptic` / `router` component segment. This needs Sid's agreement.
- No agent exists yet, so no recorded Tier 0, Tier 1 or ask-human runs. The goldens will be contract-shaped and marked synthetic.
- The spec's id regex (`ev_`, 4+ hex) differs from the contract (`ev-` + 12 hex). The contract wins.
