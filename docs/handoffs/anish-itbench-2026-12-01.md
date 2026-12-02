# Handoff: ADD-10 ITBench-AA external test (anish/itbench), 2026-12-01

Stopped early: usage limit reached. Decision (Anish, 2026-12-01): offline prep only; no model runs before the Dec 4 gate.

## Done (plan `docs/plans/anish-itbench.md`, Tasks 1–9)
- License checked: CC-BY-4.0 dataset, Apache-2.0 upstream. Revision `76df38a8` downloaded (29 GB; answers stored separately). Details in `docs/eval/itbench.md`.
- `eval/verdict_eval/itbench/`: ground-truth loader, scorer (precision at full recall, bootstrap CI), snapshot index for both file formats, offline kube/prom/jaeger/no-git backends, unchanged verdict-read server over snapshots, incident adapter over P4's builder, verdict→entities mapping, CLI (`prepare`/`serve`/`incident`/`score`).
- 134 tests in `eval/verdict_eval` plus 155 in `mcp_read`, all green at commit 5b80ce4. PR #12 (anish/incident) is merged into this branch, plus `frozen_clock` in `mcp_read/timeutil.py`.
- Request to Sid filed in `docs/platform/requests.md` (Verdict must name entities).

## Not done
- The independent code review (general-purpose reviewer) was started and then stopped at the usage limit; its findings were not read. Re-run it, then `codex-review:code`, and fix what they find.
- The real-data check that each ground-truth root-cause filter strictly matches a real object name in its snapshot. Run it before trusting strict matching.
- `python -m verdict_eval.itbench prepare` was rebuilding all 40 indexes (index v3) in the background. Re-run it; it's idempotent.
- Task 10 (runs, `results/itbench.md`) after the Dec 4 gate and Sid's agent.
