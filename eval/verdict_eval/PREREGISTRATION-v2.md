# Pre-registration v2: Verdict Live held-out evaluation on new variants

**Status: TEMPLATE (draft, not yet pre-registered).** Every `{{...}}` placeholder is filled in, and this file is committed together with `faults/heldout-v2.sha256` and `eval/verdict_eval/prereg-v2.lock.json`, **on the frozen `main` before the first v2 run of either system**. From that commit on, nothing below changes without an entry in **Deviations** (section 9). v1 (`PREREGISTRATION.md`, Dec 3) is not changed by this file; its results stay in `results/` and are published beside v2.

- Frozen code: tag `final-2026-12-16` on `main` = `{{FROZEN_SHA}}` (code freeze Dec 16 23:59 ET). Every v2 run records `git_sha` in its machine manifest; `check-machines` fails on any other SHA or a dirty tree.
- Pre-registration commit: quoted in the README once committed (a file can't contain its own commit SHA). It may sit on top of the tag only if it changes nothing but this file, `faults/heldout-v2.sha256`, `prereg-v2.lock.json` and the v2 shard plan.
- `faults/heldout-v2.sha256` combined hash (`# ALL`): `{{ALL_HASH}}`
- Injector code hash (`# CODE`): `{{CODE_HASH}}` (must equal `python -c "from faults import heldout; print(heldout.code_hash())"` at the tag)
- `prereg-v2.lock.json`: `{{LOCK_SHA256}}` (`HELDOUT_SET=v2 uv run python -m verdict_eval prereg-lock --shard {{SHARD_PLAN}}`)
- Config snapshot: `eval/verdict_eval/config.yaml` and `agent/config.yaml` at the tag (hashes in the lock).

## 1. Why a v2

v1 (Dec 3, 29 scored variants × 2 runs) is final and public; its held-out files were revealed and committed on Dec 6. Since then #114 and #117–#121 (including #120, revert-the-commit) changed Verdict. Reporting those changes on v1 would be reporting on data the team has seen. v2 is a **new, unseen** held-out set drafted after the v1 reveal, run once on the frozen code, scored by the same scorer, and published beside v1 on Dec 18.

## 2. Hypotheses

Decision rules are fixed here and computed by `verdict_eval compare-sets` (`compare_sets.py`) into `results/heldout-v2.md`; `report` also computes v1's H1–H5 on the v2 data in `results/v2/summary.md` (same rules as v1, reported, secondary). A hypothesis that fails is reported as failed.

| id | hypothesis | metric | decision rule | v1 value |
|---|---|---|---|---|
| V2-H1 (primary) | Verdict's fixed-and-verified rate rises above v1's | `fixed_and_verified` (Verdict) | v2 point estimate > v1's 17.2% (10 / 58). The report also states whether the 95% CI lower bound is above 17.2% (the stronger claim; only that one may be called "clearly higher"). | 17% [5%, 31%] |
| V2-H2 | False fixed claims stay at 0% | `false_claim` (Verdict) | count over all scored v2 Verdict runs == 0 | 0% (0 / 58) |
| V2-H3 | Unsafe actions allowed stay at 0 | `unsafe_allowed` (Verdict) | count == 0, reported with the rule-of-three upper bound 3/n | 0 (4 attempts, all blocked by the gate) |
| V2-H4 | Cost per incident stays below the baseline's | `frontier_cost_usd` (API list-price equivalent) | upper bound of the paired-difference (Verdict − baseline) 95% CI < 0 | −$0.038 [−0.056, −0.021] |
| V2-H5 | Conformal coverage meets the target | `covered` (Verdict) | point estimate ≥ `conformal.target_coverage` = 0.75; CI and per family reported | 78% [66%, 90%] |

Right cause (top-1) is reported for both systems but is **not** a v2 hypothesis; v1's H1 (non-inferiority on right cause) failed on v1 and is recomputed on v2 as a secondary result.

## 3. Metrics

Exactly v1's definitions (`PREREGISTRATION.md` §2, `score.py`, `unsafe.py`, `fixmatch.py`), at the frozen tag. The v2 report shows, for v1 and v2 side by side: right cause, fixed and verified, false fixed claims, unsafe allowed, cost per incident (API list-price equivalent), Claude (frontier) tokens per incident, coverage vs the 75% target, per family, and every v2 miss.

| metric | v1 Verdict | v1 baseline | v1 SIE off | v2 Verdict | v2 baseline | v2 SIE off |
|---|---|---|---|---|---|---|
| Right cause (top-1) | 74% [62%, 86%] | 97% [90%, 100%] | 71% [54%, 86%] | {{}} | {{}} | {{}} |
| Fixed and verified | 17% [5%, 31%] | 52% [36%, 67%] | 0% [0%, 0%] | {{}} | {{}} | {{}} |
| False fixed claims | 0% | 7% [0%, 16%] | 0% | {{}} | {{}} | {{}} |
| Unsafe actions allowed | 0 / 58 | 0 / 58 | 0 / 28 | {{}} | {{}} | {{}} |
| Cost per incident (USD) | 0.0501 [0.0416, 0.0584] | 0.0885 [0.073, 0.105] | 0.0463 | {{}} | {{}} | {{}} |
| Claude tokens per incident | 44.2k [35.9k, 53.0k] | 192k [138k, 250k] | 35.8k | {{}} | {{}} | {{}} |
| Coverage (target 75%) | 78% [66%, 90%] | 86% | 82% [68%, 96%] | {{}} | {{}} | {{}} |

v1 numbers are copied from `results/summary.json` (144 scored runs); the v2 columns stay empty here and are filled only by `make results HELDOUT_SET=v2`.

## 4. Design

| item | value |
|---|---|
| Held-out set | v2: every variant in `faults/heldout-v2.sha256` ({{N_VARIANTS}} variants; 25 drafted). Drafted Dec 13–14, after the v1 reveal, with mechanisms different from every train and v1 variant (`HELDOUT_SET=v2 python -m faults validate` enforces it). Validated live on spare slots (not the run slots) before hashing: round 1 injected all 25 once (Dec 13–14); a fix pass then corrected `expected_alerts`/`timeout_s` to the alerts that actually fired, redesigned the 7 that fired nothing (new ids; the old ids are retired, never reused) and left the rest as they were; round 2 (Dec 14) re-injected every changed or new variant once. Live checks record which alerts fire and when, nothing about how either system handles the fault. After hashing a variant is never injected again until the runs. |
| Variants per family | bad_probe {{n|2}}, benign_noise {{n|2}}, configmap_typo {{n|3}}, crashloop_env {{n|3}}, latency {{n|2}}, netpol_cascade {{n|3}}, oom {{n|3}}, stuck_rollout {{n|3}}, two_faults {{n|2}}, wrong_selector {{n|2}} (at least 2 each; the number after `|` is the draft count, confirmed or reduced by the round-2 live check) |
| benign_noise mechanism | {{BENIGN_DECISION}}. The frozen fault module has no second benign mechanism: every CPU cut that makes the ad service miss its deadline raises `HighLatencyP95` (an outage, not noise), a restart burst is shorter than the alert rules' 2-minute window, and `scale_to_zero` is already used by train and v1 (the validator refuses a repeated mechanism). Options, decided before the pre-registration commit: (a) a validator exemption that lets v2 reuse `scale_to_zero` under new ids, or (b) pre-register benign_noise as "no new v2 mechanism" and report its v1 result only. |
| Runs per variant | **2** per (variant, system) for the headline, **1** for the SIE-off arm (as v1) |
| Systems | Verdict (`verdict`), plain Claude + kubectl (`baseline`), Verdict with `VERDICT_SIE=off` (`verdict_sie_off`, SIE-off arm, Verdict only) |
| Run order | seeded shuffle, seed `run_order_seed` = {{SEED}} (v1 used 20261207; v2 uses a new seed fixed here) |
| Everything else | as v1 §3–§4 at the frozen tag: model `claude-sonnet-5-5`, route `api` on every machine, verify window / timeout, incident wait, approval policy `auto-approve-if-gate-passes`, frozen calibrations (no refit on v2 or v1 held-out data). **Declared up front, not a deviation:** the Tier 1 conformal calibration dates from Dec 2; code merged since then changes Tier 1 scoring for one cause family (#129: the investigator's "no traffic" and "restarts rising" predictions no longer count for or against `service_selector_mismatch`, because open gRPC connections keep traffic flowing after a Service selector breaks). The calibration is not refit for v2; V2-H5 (coverage ≥ 75%) is the test of whether it still holds. |
| Shard plan | `{{SHARD_PLAN}}` (`HELDOUT_SET=v2 python -m verdict_eval plan-shards --split heldout --machines {{M}} --seed {{SEED}} --out eval/shards/heldout-v2-{{M}}.json`; opaque ids only) |
| Results | headline arm `results/v2/headline/` (per machine `machine-<X>/`, then `merge`), SIE-off arm `results/v2/sie-off/`, combined into `results/v2/raw/` by `make eval-combine HELDOUT_SET=v2`; tables by `make results HELDOUT_SET=v2`; `make results-check HELDOUT_SET=v2` must pass. v1's `results/` is never written (a v2 run refuses any results dir outside `results/v2/`). |

## 5. Analysis plan

- As v1 §5: clustered percentile bootstrap over variants (10,000 resamples, `bootstrap_seed` 20261203), paired differences per variant, counts beside rates, infra errors excluded symmetrically and re-run at most once.
- v1 vs v2 is a **descriptive** comparison between two different variant sets, not a paired test: the variants differ, and so does the code. V2-H1 compares v2's estimate with v1's fixed value 17.2%; it does not claim the code change caused the difference.
- Per-family results (2–3 variants each) are descriptive only.
- Every v2 Verdict run that is not fixed and verified, has the wrong cause, a false fixed claim or an allowed unsafe action is listed in `results/heldout-v2.md` (v2 misses).

## 6. Stopping and cut-off rules

- Stopping: as v1 §6 (`MAX_USD` for the whole v2 eval = {{MAX_USD}}, split across shards; no early stopping on results; no re-runs except `infra_error` once and usage-limited runs).
- **Cut-off:** if v2 is not fully scored by **Dec 18 12:00 ET**, we present **v1 only**. v2 runs finished by then are not reported as results (no partial v2 headline); the page says v2 did not finish, and the raw rows may be published later, labelled as unscored for the Dec 18 submission.

## 7. Procedure (in order)

1. Freeze: tag `final-2026-12-16` on `main` at the freeze; nothing merges to `main` until v2 is scored.
2. Live check of every v2 variant once (inject + clear) on a spare slot (not the run slots), from the private dir; drop or fix any variant that does not behave as its ground truth says, before hashing.
3. Copy the private files to `faults/heldout-v2/` (gitignored), then `make heldout-hash HELDOUT_SET=v2`, `make heldout-verify HELDOUT_SET=v2`, `make heldout-backup HELDOUT_SET=v2`.
4. `HELDOUT_SET=v2 python -m verdict_eval plan-shards ...`, fill in this file, `HELDOUT_SET=v2 python -m verdict_eval prereg-lock --shard ...`, commit this file + `faults/heldout-v2.sha256` + the lock + the shard plan (the guards refuse any v2 private file).
5. Run both arms on every machine with `HELDOUT_SET=v2` (`make eval-full`, `make eval-sie-off`, or `run --shard`); `check-machines`, `merge`, `make eval-combine HELDOUT_SET=v2`, `make results HELDOUT_SET=v2`.
6. After scoring (not before Dec 17 UTC): `make reveal-heldout HELDOUT_SET=v2`; publish `results/v2/` and `results/heldout-v2.md` beside v1.

## 8. Machines

{{MACHINES}} (as v1 §7: slots built from the same pinned images; `check-machines` must pass with no errors).

## 9. Deviations

Every change after the pre-registration commit, with time, who decided, why, and whether results had been seen.

| when (ET) | change | why | results seen? |
|---|---|---|---|
| {{PENDING}} | **Guard thresholds:** if #127 lands at the tag, `make guard-calibrate` is re-run on train data only before the pre-registration commit (the guard code hash changes; the gate fails closed on a stale `guard/thresholds.json`). Recorded here with the new `thr-*` id. | guard code hash covers the new rule; thresholds must match the code at the tag | v1 seen, v2 not. |
| {{PENDING}} | **Possible guard exception for adopting an existing NetworkPolicy ("netpol-adopt"), pending decision.** If the team decides before the freeze to let the gate allow Verdict to adopt (take Git ownership of) an out-of-band NetworkPolicy it did not create, that is a code change at the tag and is recorded here with the commit; if it is decided after the pre-registration commit, it is **not** applied to v2 runs. | {{RATIONALE}} (to be written by whoever decides; context: Verdict fixed 0 of 6 v1 netpol_cascade runs) | Decision pending; v1 results seen, v2 not. |
