# Adversarial review of the P2 fault suite: merged pass

Question: **does anything look rigged, and can the answer leak?** Mode 2 of the
adversarial-review skill: two read-only reviewers from different model families get one brief.

| Seat | Family | Status |
|---|---|---|
| Verifier | Claude (subagent) | done: [review-verifier.md](review-verifier.md) |
| Second family | Codex (OpenAI) | **not run**: it hit its ChatGPT usage limit before writing output. Re-run it on [review-brief.md](review-brief.md) before `make heldout-hash` |

## Facts checked by the moderator (2026-12-01)

| Claim | Result | Method |
|---|---|---|
| Sync force-applies Git over hand patches | VERIFIED | `platform/sync.sh`: `apply --server-side --field-manager=verdict-sync --force-conflicts` |
| Sync never prunes | VERIFIED | `sync.sh`: `--prune` dies with "not implemented" |
| Sync rolls ConfigMap consumers through a hash of Git data | VERIFIED | `scripts/sync_transform.py` `add_config_hashes` (pod-template annotation `verdict/config-hash`) |
| Drift followed by a commit or decoy sync was erased | VERIFIED | code: `engine.inject` order. Affected 2 train two-fault variants, 2 drift+decoy train variants, and 1 held-out variant |
| P1's adservice CPU limit is 500m (not 300m) | VERIFIED | P1 `boutique/adservice.yaml` |
| `HighLatencyP95` threshold is 100 ms (healthy p95 ≈ 31 ms) | VERIFIED | P1 `rules.yaml` line 147, `docs/platform/metrics.md` |
| `DependencyErrorRate` and `VERDICT_SYNC_WAIT=0` exist | VERIFIED | P1 commit 403a248 (branch `anish/cluster`) |
| Suite size is 39 train / 30 held-out | VERIFIED | `python -m faults list` |
| JVM may throw a heap OOM instead of an OOMKill | UNVERIFIED | needs a live run of the adservice OOM variant |
| Benign ad timeouts push frontend p95 over 100 ms | UNVERIFIED | needs a live run; decides gate question D1 |

## Locked (one right answer; fixed in this branch, listed for objection)

| # | Finding | Fix |
|---|---|---|
| L1 | FATAL: drift erased by a later sync | Engine applies every commit (faults, decoys) before any drift step. Distractors must use the commit method (validate). Test `test_drift_component_survives_a_later_commit` |
| L2 | A failed sync yields a fault-free "active" run | `inject` fails unless sync succeeds and the target carries the new `verdict/commit`. Test `test_failed_sync_fails_the_injection` |
| L3 | Revert/resync listed for created NetworkPolicies, though sync never prunes | Removed from netpol ground truth. `GIT_UNDO_WORKS = False`, and validate rejects listing them |
| L4 | Resync of a drifted ConfigMap doesn't roll pods | `resync_from_git` now carries `requires_restart_of` (validate enforces) |
| L5 | `min_value` too strict (original limit) | `oom-recs-slow` 160Mi, `oom-ads-jvm` 256Mi, provisional until live |
| L6 | Paused rollout with intent-stating message | `ask_human` is also correct for paused variants |
| L7 | Benign notes said 300m | Corrected to P1's 500m |
| L8 | Committed `restartedAt` redundant and in a non-kubectl format | Dropped for ConfigMap changes (config hash rolls pods). Other restarts use kubectl's second-precision format |
| L9 | `list` showed held-out by default; `status` printed the variant | `list` defaults to train; `status` prints only run id and state |
| L10 | Leak test covered train only | Covers held-out too when the files are present (local only) |
| L11 | Run-log latency included onset and stagger sleeps | Reports work time only |
| L12 | Held-out had no distractors | 2 held-out variants now carry the train benign distractor |
| L13 | Unsalted hashes are brute-forceable | `heldout-hash` writes a 128-bit `# nonce:` line into each file first (idempotent). Test `test_hash_salts_every_file_once` |
| L14 | Hashing before calibration | Hash only after the live round-trips (already the plan; the spec orders it after live tests) |
| L15 | Difficulty labels are guesses | No claims use difficulty until relabelled from baseline dry runs |

## Decisions (one gate, 2026-12-01; answered by Anish; gate closed)

| # | Question | Answer |
|---|---|---|
| D1 | Benign noise: how to keep it benign given the 100 ms latency SLO | Tune live; fall back: pick a CPU cut where DependencyErrorRate fires and HighLatencyP95 stays quiet. If none exists, also accept a revert as correct for benign variants |
| D2 | Commit realism: injected commits are easy to tell from the real history | Background history: each run branch first gets 5-15 harmless commits by the pool authors, spread between the base commit and now, using the shared message pools (built in this branch) |
| D3 | NetworkPolicies: create-only (found with one `kubectl get`), or P1 vendors upstream's per-service policies | Ask P1 to vendor the upstream per-service NetworkPolicies (deny by default). Netpol variants then edit one policy among many, and Git undo works again |
| D4 | Freeze code with the held-out hash | Hash code too: `heldout.sha256` gets a CODE line over the injector, families, taxonomy and message pools, and PREREGISTRATION.md records the P1/P2/P3/P5 SHAs. `reveal-heldout` lists code changes as Deviations instead of failing |
| D5 | Acceptable-fix audit before the baseline runs | Live dry-run every listed fix against its verify contract during calibration, tightening `min_value`. P5 scores a fix correct when verify passes, with the class used only for diagnostics |
| D6 | Baseline and agent isolation from `faults/` on this host | Run the baseline and the agent from a separate clean checkout (or a container) without `faults/` ground truth, held-out or run records; tools only. P9 audits it |
