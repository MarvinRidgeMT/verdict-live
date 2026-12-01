# Handoff: P6 training history, branch `anish/history` (2026-12-01)

## Status
- DONE (offline parts, verified 2026-12-01 by `uv run pytest -q`: 194 passed, 3 live skipped;
  `make lint` clean; `make history-sim`: 113 samples, validation PASS, baseline_health passed):
  plan math, family balancing, held-out guard, sample layout and labels file, runner with
  resume, validation, summary/README, packaging, CLI and make targets. All of it runs only
  against `SimulatedPlatform`. **Nothing has touched the cluster.**
- DONE: reviews. A subagent code review (superpowers:requesting-code-review) and Codex
  (`codex-review:code`, 4 rounds, final VERDICT: APPROVED). All critical and warning findings fixed.
- NOT STARTED: wiring P1–P4 into `ClusterPlatform`, the live OOM test, the overnight run,
  validation of real data, committing README/plan/summary, the archive.

## Decisions
- **One adapter for everything P1–P4 provide** (`eval/verdict_eval/history/platform.py`). Why: P1–P4
  were not merged; wiring is then one class, nothing else changes.
- **Samples are spread evenly across families instead of a flat K per variant** (`allocate_repeats`).
  Why: with K per variant, family counts follow variants per family, so the spec's own ±20% rule
  fails on any uneven catalog. K from the spec's formula is still the budget; each variant gets ≥ 2.
- **Balance is pairwise:** the largest fault family ≤ 1.2 × the smallest (healthy excluded).
- **ETA can exceed the budget:** healthy samples (~15%) come on top of the K formula, and K ≥ 2
  is enforced. `plan` prints a warning. Not changed, because the spec gives the formula.
- **No-alert windows (healthy, quiet benign noise) draw one shared jittered length**, counted from
  injection (onset included). Why: a constant healthy window gave the label away by length.
- **The incident window opens at injection, after the reset.** Why: otherwise every incident,
  healthy ones included, shows restarts caused by the reset. `timeline.json` is relative to
  `sample_start_s` (before the reset).
- **The leak check runs on the staged `<id>.tmp` folder before the rename**, so a leaky sample
  never looks finished. Variant ids are matched as plain substrings.
- **Run log:** one line per sample (`component=platform`, `tool=history_sample`, `tier=platform`),
  with only a fixed failure category, never a reason (reasons can name a variant).
- **Resume reruns anything not `ok`**, failed samples included. Partial folders are discarded.
- **Healthy share off target is a warning, not a failure.** Missing planned samples is a warning.
  A sample outside the plan is a failure.
- **`package` refuses unless validation passed and the data's fingerprint still matches**
  (`--force` overrides). It re-checks after archiving.
- **zstd through the CLI** (`brew install zstd`): the project's Python 3.12 `tarfile` has no zstd.
- **Held-out guard error is not an `OSError`**, so `except OSError` in a loader can't hide it;
  refused opens are recorded and fail the load even if swallowed.

## Changes
Branch `anish/history` (pushed). Commits: `13abb41` feat (first version), `ef73fd9` merge P0 +
layout, `fcdbac8` / `ca328cf` / `5fb6d75` review fixes, `f1d9b93` merge main (#2),
`6d086a8` tests moved next to the package. Draft PR: https://github.com/MarvinRidgeMT/verdict-live/pull/7
Files: `eval/verdict_eval/history/*.py`, `eval/verdict_eval/history/tests/`, `eval/history.mk`,
one `include` line in `Makefile`, `.gitignore` (`data/history-sim/`, `history-*.tar.zst`,
`.coverage`), `docs/plans/anish-history.md`, this file.

## Verification
- Ran `uv run pytest -q`: 194 passed, 3 skipped (live).
- Ran `make lint`: clean.
- Ran `make history-sim`: 113 samples, validation PASS. Ran `package` on it: 38 KB archive,
  unpacked with `zstd -dc … | tar -t`.
- Ran `uv run python -m verdict_eval.history run --yes` (real mode): exits 2 at "loading train
  variants needs P2", before any cluster call.
- UNVERIFIED: everything against the real cluster. Real incident shape from P4, real P2 timings,
  how long reset/clear really take, real log sizes and disk use, `assert_kind_context` and the
  lock inside a real run, the 8 h ETA.

## Blockers
- **P1–P4 not merged** (expected 2026-12-03). Unblocked by: those PRs landing on `main`.
- ~~**Lock re-entrancy.**~~ RESOLVED 2026-12-01 by PR #5 (merged to `main`): nested
  `cluster_lock()` calls and child processes see `VERDICT_CLUSTER_LOCK_HELD` and don't re-lock.
  An earlier version of this note said P1–P4 functions must not take the lock; that no longer
  applies once `main` (with #5) is merged into this branch.
- **Status re-checked 2026-12-01:** P1 #8, P3 #11, P4 #12 are open; P2 (`anish/faults`) has no PR
  yet. Decision (Anish): wait for all four to merge rather than wire against open branches.
  Re-verify: `git fetch && git ls-tree -r --name-only origin/main faults incident verify`.
- **P4 must produce a schema-valid incident for a window with no alert.** The schema needs ≥ 1 alert,
  so use the always-firing `Watchdog` alert (severity `none`), as the simulator does. Unblocked by:
  P4 agreeing to that (or a schema change from P0).
- **P2's catalog must map onto `Variant`:** `variant_id, family, split, label, method,
  onset_delay_s, time_to_alert_s, expects_alert, distractor, root_cause`. Held-out files live
  under `faults/heldout/` (the guard matches any path component containing heldout/held_out/held-out).

## Next action
After P1–P4 merge:
```bash
cd /Users/anishmeruva/verdict-live/.claude/worktrees/p6-training-history-a9a7bd   # or a fresh worktree on anish/history
git fetch && git merge origin/main
```
Then fill in the `NotWiredError` methods of `ClusterPlatform` in
`eval/verdict_eval/history/platform.py` (load_train_variants, timing_estimate, reset, set_load,
inject, clear, wait_for_alert, verify, build_incident, collect_evidence, leak_findings), run
`uv run pytest -q`, then `make history-plan`. **Tell Anish before** running
`RUN_LIVE=1 uv run pytest -m live eval/verdict_eval/history/tests/test_live.py` and the overnight
`make history`. After the run: `make history-validate`, `make history-artifacts`, commit those three
files, `make history-package`, and report size and path.

## Skills Review
- ✅ superpowers:requesting-code-review: a reviewer subagent found 4 important issues (window-length
  label cue, window covering the reset, balance failing by construction, guard bypasses). All fixed and tested.
- ✅ codex-review:code: 4 rounds, ending APPROVED. Found path traversal through `sample_id`,
  leak-check ordering, and stale-validation packaging. All fixed.
- ✅ data:validate-data / data:explore-data: added dedupe, null/type rules, join checks both ways,
  timeline order rules and a per-family profile (alert rate = false-alarm rate on healthy).
- ⚠️ superpowers:test-driven-development: the first version was written with its tests in the same
  pass, not test-first. Later fixes added tests alongside each fix.
- ⚠️ superpowers:writing-plans: the plan doc was written after the fact (`docs/plans/anish-history.md`).
- ⚠️ zizi-skills:source-driven-development with Firecrawl: not used. Nothing version- or flag-sensitive was
  taken from memory beyond the stdlib (`tarfile` has zstd only from 3.14, confirmed locally) and the
  repo's own contracts.
- Environment: **Automated checks.** No CI ran on this branch. `make lint` and `make test`
  exist but nothing enforces them on PRs. Proposed: a GitHub Actions job running both.
