# Merge captain handoff (2026-12-01, claude-code)

Stopped early: usage limit. Worktree `.claude/worktrees/merge-captain-c4da46`; local branches `mc/<topic>` track the PR branches (push with `git push origin mc/<topic>:<branch>`).

| PR | State | Notes |
|---|---|---|
| #18 P2 faults | **merged** | Fixed red CI: test pinned `benign-ads-cpu-a` at 120m, spec recalibrated to 200m in 8435c9b. Committed `faults/heldout.sha256` (30 specs + GT, hashes only; `ALL 523d5ec8…`, `CODE 78951e90…`). Nonces added to the private files in the p2 worktree; fresh backup `~/verdict-private/heldout-20261201-195531-nonced.tar.gz`. Lock request was already fixed on the branch (`lock()` calls `cluster_lock()`); both requests marked done. |
| #11 P3 verify | **merged** | platform.mk: main + verify's kubeconfigs recipe + `include platform/verify.mk`. ruff-formatted `docs/platform/verify.md`. |
| #12 P4 incident | **merged** | Makefile includes both faults.mk and incident.mk. |
| #6 P5 eval | **pushed, not merged** | Merged main (pyproject: main's `mcp>=1.20,<2` + matplotlib; `uv lock` regenerated). Fixed 2 failures from P2 landing: fixture incident ids/fingerprints → schema-valid; live-platform test hides `faults.catalog`. Pre-registration untouched. Last local `make ci` before the fix: only those 2 failed; the fix passes contracts + those tests. **Next: wait for fast-ci on 147ce4c, then merge.** |
| #7, #3, #22, #25, #23, #29, #27, #24, #17, #19 | not started | Follow M0 order. #23 retarget to main (now possible: #11 merged). #24 retarget after #6. |
| #16, #20, #28, #26 | left open per M0 | S0 says #20 (and #31) need a history scrub: gt-path guard hits in `postmortem/load.py`. |

Also still to do: `make integrate` / `make e2e`, note in `docs/integration/gates-state.yaml`, one line on each paused session's PR.
Reusable: `resolve_rows.py` (in the session scratchpad) pairs requests.md table rows by their first four cells and keeps the closed status.
